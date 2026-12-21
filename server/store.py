"""Thread-safe SQLite + FTS5 storage engine for KnowledgeVault MCP.

Design choices:
- Zero external infrastructure: relies solely on Python's stdlib ``sqlite3``.
- External-content FTS5 virtual table (``porter unicode61`` tokenizer) kept in
  sync via SQLite triggers so the full-text index can never drift from ``notes``.
- Weighted BM25 ranking (title=5.0, body=1.0, tags=3.0) with strict query
  sanitization so special characters cannot trigger FTS5 syntax errors.
- SHA-256 content hashing enables idempotent file ingestion.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from server.models import (
    Note,
    NoteSummary,
    RelatedNote,
    SearchHit,
    TagCount,
    VaultStats,
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
_TAG_RE = re.compile(r"[^a-z0-9-]+")
_STOP_WORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "over",
        "are", "was", "were", "will", "how", "what", "when", "where", "why",
        "using", "use", "via", "vs", "about", "notes", "note", "guide", "overview",
    }
)


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO 8601 format."""

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_tags(tags: list[str] | None) -> list[str]:
    """Normalize, deduplicate, and sort tags into lowercase kebab-case tokens."""

    if not tags:
        return []

    cleaned: set[str] = set()
    for raw in tags:
        slug = _TAG_RE.sub("-", raw.strip().lower()).strip("-")
        if slug:
            cleaned.add(slug)
    return sorted(cleaned)


def compute_content_hash(title: str, content: str) -> str:
    """Compute a deterministic SHA-256 hash of normalized note title and body."""

    payload = f"{title.strip()}\n---\n{content.strip()}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_fts_query(raw_query: str) -> str:
    """Convert free-form user text into a safe FTS5 MATCH query.

    Each token is double-quoted and OR-joined with prefix matching disabled on
    single-character terms, preventing FTS5 syntax errors from characters such
    as ``:``, ``"``, ``(``, ``)``, ``*``, or boolean operator words.
    """

    tokens = _TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""

    clauses: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        lowered = token.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        safe = token.replace('"', "")
        if len(safe) >= 3:
            clauses.append(f'"{safe}"*')
        else:
            clauses.append(f'"{safe}"')
    return " OR ".join(clauses)


class KnowledgeVaultStore:
    """SQLite + FTS5 persistence layer for notes, tags, and search."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path) if str(db_path) != ":memory:" else Path(":memory:")
        self._is_memory = str(db_path) == ":memory:"
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def initialize(self) -> None:
        """Open the SQLite database and create schema + FTS5 triggers."""

        with self._lock:
            if self._conn is not None:
                return

            if not self._is_memory:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)

            target = ":memory:" if self._is_memory else str(self.db_path)
            conn = sqlite3.connect(target, check_same_thread=False)
            conn.row_factory = sqlite3.Row

            if not self._is_memory:
                conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.execute("PRAGMA foreign_keys = ON;")

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    tags_text TEXT NOT NULL,
                    source TEXT,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_notes_content_hash
                    ON notes(content_hash);
                CREATE INDEX IF NOT EXISTS idx_notes_updated_at
                    ON notes(updated_at DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
                    title,
                    content,
                    tags_text,
                    content='notes',
                    content_rowid='rowid',
                    tokenize='porter unicode61'
                );

                CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
                    INSERT INTO notes_fts(rowid, title, content, tags_text)
                    VALUES (new.rowid, new.title, new.content, new.tags_text);
                END;

                CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, title, content, tags_text)
                    VALUES ('delete', old.rowid, old.title, old.content, old.tags_text);
                END;

                CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, title, content, tags_text)
                    VALUES ('delete', old.rowid, old.title, old.content, old.tags_text);
                    INSERT INTO notes_fts(rowid, title, content, tags_text)
                    VALUES (new.rowid, new.title, new.content, new.tags_text);
                END;
                """
            )
            conn.commit()
            self._conn = conn

    def close(self) -> None:
        """Close the underlying SQLite connection safely."""

        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> KnowledgeVaultStore:
        self.initialize()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.initialize()
        assert self._conn is not None
        return self._conn

    @staticmethod
    def _row_to_note(row: sqlite3.Row) -> Note:
        return Note(
            id=row["id"],
            title=row["title"],
            content=row["content"],
            tags=json.loads(row["tags_json"]),
            source=row["source"],
            content_hash=row["content_hash"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_summary(row: sqlite3.Row) -> NoteSummary:
        return NoteSummary(
            id=row["id"],
            title=row["title"],
            tags=json.loads(row["tags_json"]),
            source=row["source"],
            word_count=len(row["content"].split()),
            updated_at=row["updated_at"],
        )

    def create_note(
        self,
        title: str,
        content: str,
        tags: list[str] | None = None,
        source: str | None = None,
    ) -> Note:
        """Validate and persist a new note."""

        clean_title = title.strip()
        clean_content = content.strip()
        if not clean_title:
            raise ValueError("Note title cannot be empty.")
        if not clean_content:
            raise ValueError("Note content cannot be empty.")

        norm_tags = normalize_tags(tags)
        tags_text = " ".join(norm_tags)
        clean_source = source.strip() if source and source.strip() else None
        note_id = f"note-{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()
        digest = compute_content_hash(clean_title, clean_content)

        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO notes (
                    id, title, content, tags_json, tags_text,
                    source, content_hash, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    note_id,
                    clean_title,
                    clean_content,
                    json.dumps(norm_tags),
                    tags_text,
                    clean_source,
                    digest,
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()

        return self._row_to_note(row)

    def get_note(self, note_id: str) -> Note:
        """Fetch a single note by ID or raise ``KeyError``."""

        clean_id = note_id.strip()
        with self._lock:
            conn = self._require_conn()
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (clean_id,)).fetchone()

        if row is None:
            raise KeyError(f"Note not found: {clean_id}")
        return self._row_to_note(row)

    def find_by_content_hash(self, content_hash: str) -> Note | None:
        """Return an existing note matching a SHA-256 content hash, if any."""

        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT * FROM notes WHERE content_hash = ? LIMIT 1",
                (content_hash,),
            ).fetchone()
        return self._row_to_note(row) if row is not None else None

    def update_note(
        self,
        note_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        tags: list[str] | None = None,
        source: str | None = None,
    ) -> Note:
        """Update selected fields on an existing note and refresh FTS5 index."""

        with self._lock:
            existing = self.get_note(note_id)
            new_title = title.strip() if title is not None else existing.title
            new_content = content.strip() if content is not None else existing.content
            if not new_title:
                raise ValueError("Note title cannot be empty.")
            if not new_content:
                raise ValueError("Note content cannot be empty.")

            new_tags = normalize_tags(tags) if tags is not None else existing.tags
            new_source = (
                source.strip() if source and source.strip() else None
            ) if source is not None else existing.source
            now = utc_now_iso()
            digest = compute_content_hash(new_title, new_content)

            conn = self._require_conn()
            conn.execute(
                """
                UPDATE notes
                SET title = ?, content = ?, tags_json = ?, tags_text = ?,
                    source = ?, content_hash = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_content,
                    json.dumps(new_tags),
                    " ".join(new_tags),
                    new_source,
                    digest,
                    now,
                    existing.id,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM notes WHERE id = ?", (existing.id,)
            ).fetchone()

        return self._row_to_note(row)

    def delete_note(self, note_id: str) -> bool:
        """Delete a note by ID. Returns True if a row was removed."""

        clean_id = note_id.strip()
        with self._lock:
            conn = self._require_conn()
            cursor = conn.execute("DELETE FROM notes WHERE id = ?", (clean_id,))
            conn.commit()
            return cursor.rowcount > 0

    def list_notes(
        self,
        *,
        tag: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[NoteSummary]:
        """List note summaries ordered by most recently updated."""

        safe_limit = max(1, min(limit, 100))
        safe_offset = max(0, offset)
        target_tag = normalize_tags([tag])[0] if tag and tag.strip() else None

        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                "SELECT * FROM notes ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()

        summaries: list[NoteSummary] = []
        for row in rows:
            summary = self._row_to_summary(row)
            if target_tag and target_tag not in summary.tags:
                continue
            summaries.append(summary)

        return summaries[safe_offset : safe_offset + safe_limit]

    def list_all_notes(self) -> list[Note]:
        """Return every note in the vault ordered by most recently updated."""

        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                "SELECT * FROM notes ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()
        return [self._row_to_note(row) for row in rows]

    def search_notes(
        self,
        query: str,
        *,
        tag: str | None = None,
        limit: int = 10,
    ) -> list[SearchHit]:
        """Search notes using SQLite FTS5 weighted BM25 ranking."""

        fts_query = build_fts_query(query)
        if not fts_query:
            raise ValueError("Search query must contain at least one alphanumeric term.")

        safe_limit = max(1, min(limit, 50))
        target_tag = normalize_tags([tag])[0] if tag and tag.strip() else None

        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT
                    n.id,
                    n.title,
                    n.tags_json,
                    n.source,
                    n.updated_at,
                    snippet(notes_fts, 1, '[', ']', '...', 24) AS hit_snippet,
                    bm25(notes_fts, 5.0, 1.0, 3.0) AS rank_score
                FROM notes_fts
                JOIN notes AS n ON n.rowid = notes_fts.rowid
                WHERE notes_fts MATCH ?
                ORDER BY rank_score ASC
                LIMIT ?
                """,
                (fts_query, safe_limit * 5 if target_tag else safe_limit),
            ).fetchall()

        hits: list[SearchHit] = []
        for row in rows:
            tags = json.loads(row["tags_json"])
            if target_tag and target_tag not in tags:
                continue
            hits.append(
                SearchHit(
                    id=row["id"],
                    title=row["title"],
                    tags=tags,
                    snippet=row["hit_snippet"],
                    score=round(max(1e-6, -float(row["rank_score"])), 6),
                    source=row["source"],
                    updated_at=row["updated_at"],
                )
            )
            if len(hits) >= safe_limit:
                break

        return hits

    def find_related_notes(self, note_id: str, limit: int = 5) -> list[RelatedNote]:
        """Find related notes using shared tags and FTS5 keyword overlap."""

        safe_limit = max(1, min(limit, 20))
        anchor = self.get_note(note_id)
        anchor_tags = set(anchor.tags)

        # Build lightweight lexical query from title + tags (ignoring stop words).
        raw_terms = _TOKEN_RE.findall(f"{anchor.title} {' '.join(anchor.tags)}")
        keywords = [t for t in raw_terms if len(t) >= 3 and t.lower() not in _STOP_WORDS]
        fts_query = build_fts_query(" ".join(keywords[:12]))

        lexical_scores: dict[str, float] = {}
        if fts_query:
            with self._lock:
                conn = self._require_conn()
                rows = conn.execute(
                    """
                    SELECT n.id, bm25(notes_fts, 5.0, 1.0, 3.0) AS rank_score
                    FROM notes_fts
                    JOIN notes AS n ON n.rowid = notes_fts.rowid
                    WHERE notes_fts MATCH ? AND n.id != ?
                    ORDER BY rank_score ASC
                    LIMIT 25
                    """,
                    (fts_query, anchor.id),
                ).fetchall()
            for row in rows:
                lexical_scores[row["id"]] = max(1e-6, -float(row["rank_score"]))

        candidates: list[RelatedNote] = []
        for other in self.list_all_notes():
            if other.id == anchor.id:
                continue
            shared = sorted(anchor_tags.intersection(other.tags))
            lex_score = lexical_scores.get(other.id, 0.0)
            if not shared and lex_score <= 0.0:
                continue

            combined = round((len(shared) * 2.0) + lex_score, 4)
            reasons: list[str] = []
            if shared:
                reasons.append(f"shared tags: {', '.join(shared)}")
            if lex_score > 0:
                reasons.append("keyword similarity")

            candidates.append(
                RelatedNote(
                    id=other.id,
                    title=other.title,
                    tags=other.tags,
                    shared_tags=shared,
                    score=combined,
                    reason="; ".join(reasons),
                )
            )

        candidates.sort(key=lambda item: (-item.score, item.title.lower()))
        return candidates[:safe_limit]

    def list_tags(self) -> list[TagCount]:
        """Return all normalized tags with their note counts."""

        counter: Counter[str] = Counter()
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute("SELECT tags_json FROM notes").fetchall()

        for row in rows:
            for tag in json.loads(row["tags_json"]):
                counter[tag] += 1

        return [
            TagCount(tag=tag, count=count)
            for tag, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
        ]

    def get_stats(self) -> VaultStats:
        """Compute summary statistics for the vault."""

        with self._lock:
            conn = self._require_conn()
            rows = conn.execute("SELECT content, tags_json FROM notes").fetchall()

        total_words = 0
        untagged = 0
        counter: Counter[str] = Counter()
        for row in rows:
            total_words += len(row["content"].split())
            tags = json.loads(row["tags_json"])
            if not tags:
                untagged += 1
            for tag in tags:
                counter[tag] += 1

        top_tags = [
            TagCount(tag=tag, count=count)
            for tag, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:10]
        ]
        db_size = (
            self.db_path.stat().st_size
            if (not self._is_memory and self.db_path.is_file())
            else 0
        )

        return VaultStats(
            total_notes=len(rows),
            total_words=total_words,
            untagged_notes=untagged,
            unique_tags=len(counter),
            top_tags=top_tags,
            db_path=":memory:" if self._is_memory else str(self.db_path),
            db_size_bytes=db_size,
        )

    @staticmethod
    def render_note_markdown(note: Note) -> str:
        """Render a note as clean Markdown with YAML frontmatter."""

        tags_yaml = ", ".join(note.tags)
        source_line = f'source: "{note.source}"\n' if note.source else ""
        return (
            f"---\n"
            f"id: {note.id}\n"
            f'title: "{note.title}"\n'
            f"tags: [{tags_yaml}]\n"
            f"{source_line}"
            f"created_at: {note.created_at}\n"
            f"updated_at: {note.updated_at}\n"
            f"---\n\n"
            f"# {note.title}\n\n"
            f"{note.content}\n"
        )
