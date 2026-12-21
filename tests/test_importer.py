"""Unit tests for the sandboxed Markdown importer and vault exporter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.importer import (
    export_vault,
    extract_note_fields,
    import_directory,
    resolve_safe_subpath,
)
from server.store import KnowledgeVaultStore


def test_resolve_safe_subpath_blocks_traversal_and_absolute(tmp_path: Path) -> None:
    root = tmp_path / "notes"
    root.mkdir()

    with pytest.raises(ValueError, match="Path traversal"):
        resolve_safe_subpath(root, "../secret.md")

    with pytest.raises(ValueError, match="Absolute paths"):
        resolve_safe_subpath(root, str(tmp_path / "secret.md"))


def test_extract_note_fields_reads_frontmatter(tmp_path: Path) -> None:
    raw = (
        "---\n"
        'title: "Custom Title"\n'
        "tags: [mcp, Security]\n"
        "---\n\n"
        "# Ignored Heading\n"
        "Body text here.\n"
    )
    title, content, tags = extract_note_fields(raw, tmp_path / "fallback.md")
    assert title == "Custom Title"
    assert tags == ["mcp", "security"]
    assert "Body text here." in content


def test_import_directory_is_idempotent_and_reports_progress(tmp_path: Path) -> None:
    notes_dir = tmp_path / "notes"
    notes_dir.mkdir()
    (notes_dir / "a.md").write_text("# Alpha\nFirst note content.", encoding="utf-8")
    (notes_dir / "b.txt").write_text("Plain text note.", encoding="utf-8")
    (notes_dir / "ignore.png").write_bytes(b"\x89PNG")
    (notes_dir / "binary.txt").write_bytes(b"\xff\xfe\x00\x00")
    (notes_dir / "big.md").write_text("x" * 200, encoding="utf-8")

    progress_events: list[tuple[int, int, str]] = []
    with KnowledgeVaultStore(":memory:") as store:
        first = import_directory(
            store,
            notes_dir,
            max_file_bytes=100,
            default_tags=["imported"],
            progress_callback=lambda cur, total, name: progress_events.append((cur, total, name)),
        )
        assert first.imported_count == 2
        assert first.skipped_duplicate_count == 0
        assert first.skipped_invalid_count == 2  # binary.txt + big.md
        assert len(progress_events) == 4

        # Second import skips both valid notes via SHA-256 content hash.
        second = import_directory(store, notes_dir, max_file_bytes=100)
        assert second.imported_count == 0
        assert second.skipped_duplicate_count == 2
        assert second.skipped_invalid_count == 2


def test_export_vault_markdown_and_json(tmp_path: Path) -> None:
    out_dir = tmp_path / "exports"
    with KnowledgeVaultStore(":memory:") as store:
        store.create_note(title="Export Test", content="Hello vault.", tags=["demo"])

        md_result = export_vault(store, out_dir, fmt="markdown")
        assert md_result.note_count == 1
        assert Path(md_result.output_path).read_text(encoding="utf-8").startswith("---\n")

        json_result = export_vault(store, out_dir, fmt="json", filename="backup.json")
        data = json.loads(Path(json_result.output_path).read_text(encoding="utf-8"))
        assert len(data) == 1
        assert data[0]["title"] == "Export Test"

        with pytest.raises(ValueError, match="Path traversal"):
            export_vault(store, out_dir, fmt="json", filename="../escape.json")

        with pytest.raises(ValueError, match="format"):
            export_vault(store, out_dir, fmt="xml")
