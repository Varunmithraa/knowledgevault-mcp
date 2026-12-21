"""Pydantic data models shared by the storage engine and MCP server."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Note(BaseModel):
    """Full representation of a note stored in KnowledgeVault."""

    id: str
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    source: str | None = None
    content_hash: str
    created_at: str
    updated_at: str


class NoteSummary(BaseModel):
    """Lightweight representation for listings and indexes."""

    id: str
    title: str
    tags: list[str] = Field(default_factory=list)
    source: str | None = None
    word_count: int
    updated_at: str


class SearchHit(BaseModel):
    """Ranked full-text search hit returned by SQLite FTS5."""

    id: str
    title: str
    tags: list[str] = Field(default_factory=list)
    snippet: str
    score: float = Field(description="Positive BM25 relevance score (higher is better).")
    source: str | None = None
    updated_at: str


class RelatedNote(BaseModel):
    """Note deemed related via shared tags and/or FTS5 term similarity."""

    id: str
    title: str
    tags: list[str] = Field(default_factory=list)
    shared_tags: list[str] = Field(default_factory=list)
    score: float
    reason: str


class TagCount(BaseModel):
    """Aggregate count of notes carrying a normalized tag."""

    tag: str
    count: int


class VaultStats(BaseModel):
    """Snapshot of overall vault size and organization."""

    total_notes: int
    total_words: int
    untagged_notes: int
    unique_tags: int
    top_tags: list[TagCount] = Field(default_factory=list)
    db_path: str
    db_size_bytes: int


class DeleteResult(BaseModel):
    """Outcome of a note deletion call."""

    deleted: bool
    id: str
    message: str


class ImportFileResult(BaseModel):
    """Per-file outcome from a Markdown/text import run."""

    file: str
    status: str  # "imported", "skipped_duplicate", "skipped_invalid"
    note_id: str | None = None
    reason: str | None = None


class ImportReport(BaseModel):
    """Summary returned after batch importing local Markdown/text files."""

    directory: str
    imported_count: int
    skipped_duplicate_count: int
    skipped_invalid_count: int
    files: list[ImportFileResult] = Field(default_factory=list)


class ExportResult(BaseModel):
    """Summary returned after exporting the vault."""

    format: str
    output_path: str
    note_count: int
