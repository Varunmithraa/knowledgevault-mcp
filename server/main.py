"""KnowledgeVault MCP server entry point.

Exposes a local SQLite + FTS5 knowledge base over the Model Context Protocol:
- 10 annotated Tools with structured Pydantic outputs
- 3 static Resources + 2 parameterized URI Resource Templates
- 4 reusable Prompts for agentic workflows
- MCP lifespan management, Context logging, and progress reporting
- Dual transport support: ``stdio`` (default) and ``streamable-http``
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

from server.config import PROJECT_ROOT, Settings, get_settings
from server.importer import export_vault as run_export_vault
from server.importer import import_directory
from server.logging_config import configure_logging, get_logger
from server.models import (
    DeleteResult,
    ExportResult,
    ImportReport,
    Note,
    NoteSummary,
    RelatedNote,
    SearchHit,
    VaultStats,
)
from server.store import KnowledgeVaultStore

logger = get_logger(__name__)

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
CREATE_OP = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
IDEMPOTENT_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
DESTRUCTIVE_OP = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=False,
)


@dataclass
class AppContext:
    """Shared runtime state managed by the MCP server lifespan."""

    store: KnowledgeVaultStore
    settings: Settings


def create_server(
    settings: Settings | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> FastMCP:
    """Create and configure a KnowledgeVault ``FastMCP`` server instance."""

    resolved_settings = settings or get_settings()
    store_ref: list[KnowledgeVaultStore] = []

    def _active_store() -> KnowledgeVaultStore:
        if not store_ref:
            store = KnowledgeVaultStore(resolved_settings.db_path)
            store.initialize()
            store_ref.append(store)
        return store_ref[0]

    @asynccontextmanager
    async def lifespan(_: FastMCP) -> AsyncIterator[AppContext]:
        store = KnowledgeVaultStore(resolved_settings.db_path)
        store.initialize()
        store_ref.clear()
        store_ref.append(store)
        logger.info("Initialized KnowledgeVault database at %s", resolved_settings.db_path)
        try:
            yield AppContext(store=store, settings=resolved_settings)
        finally:
            store.close()
            store_ref.clear()
            logger.info("Closed KnowledgeVault database cleanly")

    mcp = FastMCP(
        name=resolved_settings.app_name,
        instructions=(
            "KnowledgeVault MCP provides persistent, searchable engineering memory "
            "backed by SQLite FTS5 with BM25 ranking. Use vault://notes/index and "
            "vault://tags to inspect available context, search_notes for ranked "
            "retrieval, get_note for full content, and create_note/update_note to "
            "persist learnings and ADRs."
        ),
        lifespan=lifespan,
        host=host,
        port=port,
        log_level=resolved_settings.log_level,  # type: ignore[arg-type]
    )

    def _ctx_store(ctx: Context) -> KnowledgeVaultStore:
        lifespan_ctx = ctx.request_context.lifespan_context
        if isinstance(lifespan_ctx, AppContext):
            return lifespan_ctx.store
        return _active_store()

    # ------------------------------------------------------------------
    # Tools (model-controlled actions with behavioral annotations)
    # ------------------------------------------------------------------

    @mcp.tool(annotations=CREATE_OP, structured_output=True)
    async def create_note(
        title: str,
        content: str,
        ctx: Context,
        tags: list[str] | None = None,
        source: str | None = None,
    ) -> Note:
        """Create a new tagged note in the knowledge vault."""

        store = _ctx_store(ctx)
        note = store.create_note(title=title, content=content, tags=tags, source=source)
        await ctx.info(f"Created note {note.id} ('{note.title}')")
        return note

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def get_note(note_id: str, ctx: Context) -> Note:
        """Fetch the full content and metadata of a note by its ID."""

        store = _ctx_store(ctx)
        return store.get_note(note_id)

    @mcp.tool(annotations=IDEMPOTENT_WRITE, structured_output=True)
    async def update_note(
        note_id: str,
        ctx: Context,
        title: str | None = None,
        content: str | None = None,
        tags: list[str] | None = None,
        source: str | None = None,
    ) -> Note:
        """Update an existing note's title, content, tags, or source."""

        store = _ctx_store(ctx)
        note = store.update_note(
            note_id,
            title=title,
            content=content,
            tags=tags,
            source=source,
        )
        await ctx.info(f"Updated note {note.id}")
        return note

    @mcp.tool(annotations=DESTRUCTIVE_OP, structured_output=True)
    async def delete_note(note_id: str, ctx: Context) -> DeleteResult:
        """Permanently delete a note from the vault by its ID."""

        store = _ctx_store(ctx)
        removed = store.delete_note(note_id)
        if removed:
            await ctx.warning(f"Deleted note {note_id}")
            return DeleteResult(deleted=True, id=note_id, message="Note deleted.")
        return DeleteResult(deleted=False, id=note_id, message="Note not found.")

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def list_notes(
        ctx: Context,
        tag: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[NoteSummary]:
        """List note summaries ordered by most recently updated, optionally filtered by tag."""

        store = _ctx_store(ctx)
        return store.list_notes(tag=tag, limit=limit, offset=offset)

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def search_notes(
        query: str,
        ctx: Context,
        tag: str | None = None,
        limit: int = 10,
    ) -> list[SearchHit]:
        """Search notes using SQLite FTS5 weighted BM25 ranking with snippets."""

        store = _ctx_store(ctx)
        hits = store.search_notes(query, tag=tag, limit=limit)
        await ctx.info(f"Search '{query}' returned {len(hits)} hit(s)")
        return hits

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def find_related_notes(
        note_id: str,
        ctx: Context,
        limit: int = 5,
    ) -> list[RelatedNote]:
        """Find related notes using shared tags and FTS5 keyword similarity."""

        store = _ctx_store(ctx)
        return store.find_related_notes(note_id, limit=limit)

    @mcp.tool(annotations=IDEMPOTENT_WRITE, structured_output=True)
    async def import_markdown_files(
        ctx: Context,
        subdir: str | None = None,
        default_tags: list[str] | None = None,
    ) -> ImportReport:
        """Safely ingest .md/.txt files from the configured import directory.

        Enforces path sandboxing, symlink checks, file-size limits, UTF-8 decoding,
        and SHA-256 content deduplication so repeated runs are idempotent.
        """

        store = _ctx_store(ctx)
        loop = asyncio.get_running_loop()

        def _report(current: int, total: int, label: str) -> None:
            loop.create_task(
                ctx.report_progress(
                    progress=current,
                    total=total,
                    message=f"Processing {label}",
                )
            )

        report = import_directory(
            store,
            resolved_settings.import_root,
            subdir=subdir,
            max_file_bytes=resolved_settings.max_import_bytes,
            default_tags=default_tags,
            progress_callback=_report,
        )
        await ctx.info(
            f"Import finished: {report.imported_count} imported, "
            f"{report.skipped_duplicate_count} duplicate, "
            f"{report.skipped_invalid_count} invalid"
        )
        return report

    @mcp.tool(annotations=IDEMPOTENT_WRITE, structured_output=True)
    async def export_vault(
        ctx: Context,
        format: Literal["markdown", "json"] = "markdown",
        filename: str | None = None,
    ) -> ExportResult:
        """Export all vault notes as a Markdown bundle or JSON file in data/exports."""

        store = _ctx_store(ctx)
        export_dir = (
            PROJECT_ROOT / "data" / "exports"
            if str(resolved_settings.db_path) == ":memory:"
            else resolved_settings.db_path.parent / "exports"
        )
        result = run_export_vault(store, export_dir, fmt=format, filename=filename)
        await ctx.info(f"Exported {result.note_count} note(s) to {result.output_path}")
        return result

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def get_vault_stats(ctx: Context) -> VaultStats:
        """Return summary statistics about notes, tags, word counts, and DB size."""

        store = _ctx_store(ctx)
        return store.get_stats()

    # ------------------------------------------------------------------
    # Resources (application-controlled read-only context)
    # ------------------------------------------------------------------

    @mcp.resource(
        "vault://notes/index",
        name="notes_index",
        description="Lightweight JSON index of all notes (id, title, tags, updated_at).",
        mime_type="application/json",
    )
    def resource_notes_index() -> str:
        summaries = _active_store().list_notes(limit=100)
        return json.dumps([item.model_dump() for item in summaries], indent=2)

    @mcp.resource(
        "vault://tags",
        name="tags_index",
        description="JSON list of normalized tags with note counts.",
        mime_type="application/json",
    )
    def resource_tags() -> str:
        tags = _active_store().list_tags()
        return json.dumps([item.model_dump() for item in tags], indent=2)

    @mcp.resource(
        "vault://stats",
        name="vault_stats",
        description="Live JSON statistics for the KnowledgeVault database.",
        mime_type="application/json",
    )
    def resource_stats() -> str:
        return _active_store().get_stats().model_dump_json(indent=2)

    @mcp.resource(
        "vault://notes/{note_id}",
        name="note_markdown",
        description="Full Markdown rendering (with YAML frontmatter) for a note ID.",
        mime_type="text/markdown",
    )
    def resource_note_markdown(note_id: str) -> str:
        store = _active_store()
        note = store.get_note(note_id)
        return store.render_note_markdown(note)

    @mcp.resource(
        "vault://tags/{tag}",
        name="notes_by_tag",
        description="JSON list of note summaries tagged with the specified tag.",
        mime_type="application/json",
    )
    def resource_notes_by_tag(tag: str) -> str:
        summaries = _active_store().list_notes(tag=tag, limit=100)
        return json.dumps([item.model_dump() for item in summaries], indent=2)

    # ------------------------------------------------------------------
    # Prompts (user-controlled reusable workflow templates)
    # ------------------------------------------------------------------

    @mcp.prompt(
        name="synthesize_topic",
        description="Search the vault and synthesize findings on a topic with note citations.",
    )
    def prompt_synthesize_topic(topic: str) -> str:
        return (
            f"You are analyzing the user's KnowledgeVault on the topic: '{topic}'.\n\n"
            "Follow these steps:\n"
            f"1. Call `search_notes` with query='{topic}' to find the most relevant notes.\n"
            "2. For the top hits, call `get_note` (or read `vault://notes/{note_id}`) and "
            "`find_related_notes` to avoid missing connected context.\n"
            "3. Produce a concise synthesis grouped by key concepts, citing note IDs inline "
            "(e.g., [note-abc12345]).\n"
            "4. Call out contradictions, outdated assumptions, and knowledge gaps worth capturing."
        )

    @mcp.prompt(
        name="capture_adr",
        description="Guide the agent to draft and persist an Architecture Decision Record (ADR).",
    )
    def prompt_capture_adr(title: str, context: str) -> str:
        return (
            f"Draft a concise Architecture Decision Record (ADR) titled '{title}'.\n\n"
            f"Background context:\n{context}\n\n"
            "Steps:\n"
            "1. Search KnowledgeVault with `search_notes` for prior decisions on this topic.\n"
            "2. Format the ADR with sections: Status, Context, Decision, Alternatives Considered, "
            "and Consequences.\n"
            "3. Save it using `create_note` with tags ['adr', ...relevant topic tags...]."
        )

    @mcp.prompt(
        name="audit_knowledge_base",
        description="Inspect vault health and flag untagged notes, gaps, or cleanup opportunities.",
    )
    def prompt_audit_knowledge_base() -> str:
        return (
            "Audit the health of this KnowledgeVault:\n"
            "1. Read `vault://stats` and `vault://notes/index`.\n"
            "2. Identify untagged notes, sparse tags, or overlapping titles that could be merged.\n"
            "3. Suggest concrete tag updates or follow-up notes to strengthen retrieval quality.\n"
            "4. Do NOT call `delete_note` without explicit user confirmation."
        )

    @mcp.prompt(
        name="interview_brief",
        description="Generate concise talking points from stored notes for an upcoming technical interview.",
    )
    def prompt_interview_brief(role: str = "Agentic AI & MCP Engineer") -> str:
        return (
            f"Prepare a sharp 5-minute interview brief for a {role} interview using my vault.\n"
            "1. Inspect `vault://tags` and search for notes covering architecture, memory, search, and security.\n"
            "2. Output: (a) 3 crisp project/system summaries, (b) key trade-offs, and "
            "(c) 5 likely follow-up questions with grounded answers citing note IDs."
        )

    return mcp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI flags for transport, network binding, and paths."""

    parser = argparse.ArgumentParser(description="Run the KnowledgeVault MCP server.")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport mode (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http transport (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Bind port for streamable-http transport (default: 8000).",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Optional override for the SQLite database path.",
    )
    parser.add_argument(
        "--import-root",
        default=None,
        help="Optional override for the sandboxed Markdown import directory.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for launching KnowledgeVault MCP."""

    args = parse_args(argv)
    settings = get_settings(db_path=args.db_path, import_root=args.import_root)
    configure_logging(settings.log_level)

    server = create_server(settings, host=args.host, port=args.port)
    if args.transport == "streamable-http":
        logger.info(
            "Starting %s on http://%s:%s/mcp (streamable-http)",
            settings.app_name,
            args.host,
            args.port,
        )
    else:
        logger.info("Starting %s over stdio transport", settings.app_name)

    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
