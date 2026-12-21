"""Sandboxed Markdown/text importer and vault exporter for KnowledgeVault MCP.

Security guarantees:
- Strictly confined to the configured root directory (rejects absolute paths,
  ``..`` path traversal, and symlinks resolving outside the root).
- Enforces an extension allowlist (``.md``, ``.markdown``, ``.txt``).
- Enforces a maximum file size limit and strict UTF-8 decoding.
- Uses SHA-256 content hashing so repeated imports are idempotent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from server.models import ExportResult, ImportFileResult, ImportReport
from server.store import KnowledgeVaultStore, compute_content_hash, normalize_tags

ALLOWED_EXTENSIONS = frozenset({".md", ".markdown", ".txt"})
_HEADING_RE = re.compile(r"^#\s+(.+?)\s*$")
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)


ProgressCallback = Callable[[int, int, str], None]


def resolve_safe_subpath(root: Path, relative_path: str | None = None) -> Path:
    """Resolve a path strictly inside ``root``, rejecting escapes."""

    resolved_root = root.resolve()
    if relative_path is None or not relative_path.strip():
        return resolved_root

    candidate = Path(relative_path.strip())
    if candidate.is_absolute():
        raise ValueError("Absolute paths are not allowed.")

    resolved = (resolved_root / candidate).resolve()
    if not resolved.is_relative_to(resolved_root):
        raise ValueError("Path traversal outside the allowed directory is not allowed.")

    return resolved


def parse_frontmatter(raw_text: str) -> tuple[dict[str, str | list[str]], str]:
    """Parse minimal ``title`` and ``tags`` frontmatter without extra deps."""

    match = _FRONTMATTER_RE.match(raw_text)
    if not match:
        return {}, raw_text

    meta: dict[str, str | list[str]] = {}
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "tags" and value.startswith("[") and value.endswith("]"):
            inner = value[1:-1]
            meta["tags"] = [item.strip().strip('"').strip("'") for item in inner.split(",") if item.strip()]
        elif key == "tags":
            meta["tags"] = [item.strip() for item in value.split(",") if item.strip()]
        elif key in {"title", "source"}:
            meta[key] = value.strip('"').strip("'")

    body = raw_text[match.end() :]
    return meta, body


def extract_note_fields(raw_text: str, file_path: Path) -> tuple[str, str, list[str]]:
    """Extract ``(title, content, tags)`` from a Markdown or text file."""

    meta, body = parse_frontmatter(raw_text)
    body = body.strip()

    title = str(meta["title"]).strip() if meta.get("title") else ""
    if not title:
        for line in body.splitlines():
            match = _HEADING_RE.match(line.strip())
            if match:
                title = match.group(1).strip()
                break
    if not title:
        title = file_path.stem.replace("_", " ").replace("-", " ").strip().title()

    tags_raw = meta.get("tags", [])
    tags = tags_raw if isinstance(tags_raw, list) else [str(tags_raw)]
    return title, body, normalize_tags(tags)


def import_directory(
    store: KnowledgeVaultStore,
    import_root: Path,
    *,
    subdir: str | None = None,
    max_file_bytes: int = 1_048_576,
    default_tags: list[str] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> ImportReport:
    """Safely ingest Markdown/text files from ``import_root`` (or a subdirectory)."""

    resolved_root = import_root.resolve()
    target_dir = resolve_safe_subpath(resolved_root, subdir)
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Import directory not found: {subdir or '.'}")

    extra_tags = normalize_tags(default_tags)
    candidates = sorted(
        path
        for path in target_dir.rglob("*")
        if path.suffix.lower() in ALLOWED_EXTENSIONS and (path.is_file() or path.is_symlink())
    )

    results: list[ImportFileResult] = []
    imported = 0
    skipped_dup = 0
    skipped_invalid = 0
    total = len(candidates)

    for index, path in enumerate(candidates, start=1):
        try:
            rel_label = path.relative_to(resolved_root).as_posix()
        except ValueError:
            rel_label = path.name

        if progress_callback is not None:
            progress_callback(index, total, rel_label)

        try:
            resolved_file = path.resolve(strict=True)
        except OSError:
            skipped_invalid += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_invalid",
                    reason="Unreadable file or broken symlink.",
                )
            )
            continue

        if not resolved_file.is_relative_to(resolved_root):
            skipped_invalid += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_invalid",
                    reason="Symlink points outside the allowed import directory.",
                )
            )
            continue

        if not resolved_file.is_file():
            continue

        size = resolved_file.stat().st_size
        if size > max_file_bytes:
            skipped_invalid += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_invalid",
                    reason=f"File exceeds size limit ({size} > {max_file_bytes} bytes).",
                )
            )
            continue

        try:
            raw_text = resolved_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            skipped_invalid += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_invalid",
                    reason="File is not valid UTF-8 text.",
                )
            )
            continue

        if not raw_text.strip():
            skipped_invalid += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_invalid",
                    reason="File is empty.",
                )
            )
            continue

        title, content, file_tags = extract_note_fields(raw_text, resolved_file)
        if not content:
            skipped_invalid += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_invalid",
                    reason="File has no body content after frontmatter.",
                )
            )
            continue

        digest = compute_content_hash(title, content)
        existing = store.find_by_content_hash(digest)
        if existing is not None:
            skipped_dup += 1
            results.append(
                ImportFileResult(
                    file=rel_label,
                    status="skipped_duplicate",
                    note_id=existing.id,
                    reason="Identical content already exists in the vault.",
                )
            )
            continue

        merged_tags = normalize_tags([*file_tags, *extra_tags])
        created = store.create_note(
            title=title,
            content=content,
            tags=merged_tags,
            source=rel_label,
        )
        imported += 1
        results.append(
            ImportFileResult(
                file=rel_label,
                status="imported",
                note_id=created.id,
            )
        )

    return ImportReport(
        directory=target_dir.relative_to(resolved_root).as_posix()
        if target_dir != resolved_root
        else ".",
        imported_count=imported,
        skipped_duplicate_count=skipped_dup,
        skipped_invalid_count=skipped_invalid,
        files=results,
    )


def export_vault(
    store: KnowledgeVaultStore,
    output_dir: Path,
    *,
    fmt: str = "markdown",
    filename: str | None = None,
) -> ExportResult:
    """Export all notes into a single Markdown bundle or JSON file inside ``output_dir``."""

    normalized_fmt = fmt.strip().lower()
    if normalized_fmt not in {"markdown", "json"}:
        raise ValueError("Export format must be 'markdown' or 'json'.")

    default_name = "vault_export.md" if normalized_fmt == "markdown" else "vault_export.json"
    chosen_name = filename.strip() if filename and filename.strip() else default_name
    target = resolve_safe_subpath(output_dir, chosen_name)
    target.parent.mkdir(parents=True, exist_ok=True)

    notes = store.list_all_notes()
    if normalized_fmt == "markdown":
        sections = [store.render_note_markdown(note).strip() for note in notes]
        payload = "\n\n---\n\n".join(sections) + ("\n" if sections else "")
    else:
        payload = json.dumps([note.model_dump() for note in notes], indent=2) + "\n"

    target.write_text(payload, encoding="utf-8")
    return ExportResult(
        format=normalized_fmt,
        output_path=str(target),
        note_count=len(notes),
    )
