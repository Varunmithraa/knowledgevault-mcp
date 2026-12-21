"""Unit tests for the SQLite + FTS5 KnowledgeVaultStore."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.store import KnowledgeVaultStore, build_fts_query, normalize_tags


def test_normalize_tags_deduplicates_and_sorts() -> None:
    assert normalize_tags(["MCP Server", "ai", "AI", "  rag/hybrid  "]) == [
        "ai",
        "mcp-server",
        "rag-hybrid",
    ]


def test_build_fts_query_sanitizes_special_syntax() -> None:
    query = build_fts_query('agent: (memory) "FTS5"* OR NOT?')
    assert query == '"agent"* OR "memory"* OR "FTS5"* OR "OR" OR "NOT"*'
    assert build_fts_query("??? ---") == ""


def test_crud_lifecycle_and_fts_sync(tmp_path: Path) -> None:
    db_path = tmp_path / "vault.db"
    with KnowledgeVaultStore(db_path) as store:
        created = store.create_note(
            title="MCP Transport Notes",
            content="Use stdio for local hosts and Streamable HTTP for remote deployments.",
            tags=["MCP", "architecture"],
            source="docs/mcp.md",
        )
        assert created.id.startswith("note-")
        assert created.tags == ["architecture", "mcp"]

        fetched = store.get_note(created.id)
        assert fetched.title == created.title

        hits = store.search_notes("streamable deployment")
        assert len(hits) == 1
        assert hits[0].id == created.id
        assert hits[0].score > 0

        # Updating a note updates the FTS5 index via trigger.
        updated = store.update_note(
            created.id,
            content="Now focused on OAuth security and token scopes.",
            tags=["mcp", "security"],
        )
        assert updated.tags == ["mcp", "security"]
        assert store.search_notes("streamable") == []
        assert len(store.search_notes("oauth security")) == 1

        # Deleting removes it from both notes table and FTS5 index.
        assert store.delete_note(created.id) is True
        assert store.delete_note(created.id) is False
        assert store.search_notes("oauth") == []
        with pytest.raises(KeyError, match="Note not found"):
            store.get_note(created.id)


def test_bm25_ranks_title_match_above_body_match() -> None:
    with KnowledgeVaultStore(":memory:") as store:
        body_note = store.create_note(
            title="Weekend Grocery List",
            content="Remember to read about sqlite and indexing later tonight.",
            tags=["personal"],
        )
        title_note = store.create_note(
            title="SQLite FTS5 Indexing",
            content="BM25 ranking with porter stemming in Python stdlib.",
            tags=["database", "search"],
        )

        hits = store.search_notes("sqlite indexing")
        assert [hit.id for hit in hits[:2]] == [title_note.id, body_note.id]
        assert hits[0].score >= hits[1].score


def test_related_notes_and_stats() -> None:
    with KnowledgeVaultStore(":memory:") as store:
        n1 = store.create_note(
            title="Agentic Memory Patterns",
            content="Episodic and semantic memory improve long-horizon MCP agents.",
            tags=["agents", "mcp", "memory"],
        )
        n2 = store.create_note(
            title="MCP Security Checklist",
            content="Validate inputs, sandbox file paths, and annotate destructive tools.",
            tags=["mcp", "security"],
        )
        store.create_note(
            title="Cooking Pasta",
            content="Boil salted water and cook al dente.",
            tags=[],
        )

        related = store.find_related_notes(n1.id)
        assert len(related) == 1
        assert related[0].id == n2.id
        assert related[0].shared_tags == ["mcp"]

        stats = store.get_stats()
        assert stats.total_notes == 3
        assert stats.untagged_notes == 1
        assert stats.unique_tags == 4
        assert stats.top_tags[0].tag == "mcp"
        assert stats.top_tags[0].count == 2


def test_search_rejects_empty_query() -> None:
    with KnowledgeVaultStore(":memory:") as store:
        with pytest.raises(ValueError, match="alphanumeric"):
            store.search_notes("   !!!   ")


def test_create_note_rejects_blank_fields() -> None:
    with KnowledgeVaultStore(":memory:") as store:
        with pytest.raises(ValueError, match="title"):
            store.create_note(title="   ", content="Valid body")
        with pytest.raises(ValueError, match="content"):
            store.create_note(title="Valid title", content="   ")


def test_tag_filtering_on_list_and_search() -> None:
    with KnowledgeVaultStore(":memory:") as store:
        store.create_note(title="RAG Overview", content="Hybrid search beats naive vector search.", tags=["rag"])
        store.create_note(title="MCP Overview", content="Protocol for connecting agents to tools.", tags=["mcp"])

        listed = store.list_notes(tag="rag")
        assert len(listed) == 1
        assert listed[0].title == "RAG Overview"

        hits = store.search_notes("search", tag="mcp")
        assert hits == []
