# KnowledgeVault MCP

A lightweight, zero-infrastructure **Model Context Protocol (MCP)** server that gives AI agents persistent, searchable engineering memory backed by **SQLite + FTS5 (BM25 ranking)**.

No Docker, no API keys, no external vector database — just Python 3.10+, the official `mcp` Python SDK (`FastMCP`), Pydantic, and Python's standard library `sqlite3`.

## Why This Project Exists

Most starter MCP repos stop at toy calculator or greeting tools. **KnowledgeVault MCP** demonstrates production-minded MCP engineering across all three core protocol primitives, dual transports, security hardening, and end-to-end protocol testing — while keeping the stack small enough to explain end-to-end in a technical interview.

## Architecture

```mermaid
flowchart LR
    Host["MCP Host\n(Claude Desktop / Cursor / VS Code)"] --> Client["MCP Client\n(stdio or Streamable HTTP)"]
    Client <-->|"JSON-RPC 2.0"| Server["KnowledgeVault FastMCP\n(server/main.py)"]
    Server --> Store["SQLite + FTS5 Engine\n(server/store.py)"]
    Server --> Importer["Sandboxed Importer / Exporter\n(server/importer.py)"]
    Importer --> Notes["Local Markdown / Text\n(sample_notes/)"]
    Store --> DB[("knowledgevault.db\nWAL + Triggers")]
```

- **Protocol isolation**: All logs go strictly to `stderr` (`server/logging_config.py`) so `stdio` JSON-RPC framing is never corrupted.
- **Factory pattern**: `create_server()` injects `Settings` cleanly and manages DB initialization/shutdown via FastMCP `lifespan`, making tests fully isolated.
- **Zero-drift search index**: SQLite `AFTER INSERT / UPDATE / DELETE` triggers keep the `notes_fts` virtual table strictly synchronized with `notes`.

## MCP Capabilities Exposed

### Tools (10) — Model-Controlled Actions

All tools return **structured Pydantic outputs** and declare explicit `ToolAnnotations` so hosts can enforce approval policies safely.

| Tool | Annotations | Description |
| --- | --- | --- |
| `create_note` | write | Create a new tagged note with title, content, tags, and optional source. |
| `get_note` | read-only, idempotent | Fetch full note content and metadata by ID. |
| `update_note` | idempotent | Update title, content, tags, or source on an existing note. |
| `delete_note` | **destructive**, idempotent | Permanently delete a note by ID. |
| `list_notes` | read-only, idempotent | List paginated note summaries, optionally filtered by tag. |
| `search_notes` | read-only, idempotent | Weighted BM25 full-text search (title 5×, tags 3×, body 1×) with snippets. |
| `find_related_notes` | read-only, idempotent | Find related notes via shared tags and FTS5 keyword similarity. |
| `import_markdown_files` | idempotent | Safely ingest `.md`/`.markdown`/`.txt` files with progress reporting and SHA-256 deduplication. |
| `export_vault` | idempotent | Export all notes as a combined Markdown bundle or JSON snapshot. |
| `get_vault_stats` | read-only, idempotent | Return note count, word count, untagged count, tag breakdown, and DB size. |

### Resources (3 Static + 2 Templates) — Application-Controlled Context

| URI | Type | MIME Type | Description |
| --- | --- | --- | --- |
| `vault://notes/index` | Static | `application/json` | Lightweight index of all notes (`id`, `title`, `tags`, `updated_at`). |
| `vault://tags` | Static | `application/json` | Normalized tags with note counts. |
| `vault://stats` | Static | `application/json` | Live vault statistics snapshot. |
| `vault://notes/{note_id}` | Template | `text/markdown` | Full Markdown note rendered with YAML frontmatter. |
| `vault://tags/{tag}` | Template | `application/json` | Note summaries matching a specific tag. |

### Prompts (4) — User-Controlled Workflow Templates

| Prompt | Arguments | Purpose |
| --- | --- | --- |
| `synthesize_topic` | `topic` | Search, follow related notes, synthesize findings with inline note ID citations, and highlight gaps. |
| `capture_adr` | `title`, `context` | Check prior decisions, draft a structured Architecture Decision Record, and save it via `create_note`. |
| `audit_knowledge_base` | — | Inspect `vault://stats` and `vault://notes/index` for untagged/stale notes without deleting anything. |
| `interview_brief` | `role` | Distill stored notes into a 5-minute interview brief with trade-offs and likely follow-up Q&A. |

## Security & Reliability Design

- **Sandboxed file ingestion & export**: Blocks absolute paths, `..` path traversal, and symlinks resolving outside the configured root directory (`resolve_safe_subpath` + `is_relative_to`).
- **Input & file hardening**: Extension allowlist (`.md`, `.markdown`, `.txt`), configurable file size limit (`KNOWLEDGEVAULT_MAX_IMPORT_BYTES`, default 1 MiB), and strict UTF-8 decoding.
- **SQL & FTS5 safety**: 100% parameterized SQL queries plus token quoting in `build_fts_query()` so malformed search syntax (`:`, `"`, `*`, `(`, `)`) never crashes SQLite.
- **Idempotent ingestion**: SHA-256 content hashing prevents duplicate notes across repeated `import_markdown_files` runs.
- **Concurrency**: SQLite WAL mode, `busy_timeout = 5000`, and an `RLock` around database operations keep sync/async handlers thread-safe.

## Quickstart

### 1. Install

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .[dev]
```

*(On macOS/Linux: `python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"`)*

### 2. Run the End-to-End Demo Client (`stdio`)

```powershell
python -m client.main
```

This spawns the MCP server over `stdio`, inspects all tools (with annotations), resources, resource templates, and prompts, imports `sample_notes/`, runs BM25 search + related-note discovery, reads `vault://notes/{note_id}` and `vault://stats`, fetches `synthesize_topic`, and demonstrates structured `isError` handling.

### 3. Run the MCP Server Directly

Local `stdio` transport (default):

```powershell
python -m server.main
```

Remote/HTTP `streamable-http` transport:

```powershell
python -m server.main --transport streamable-http --host 127.0.0.1 --port 8000
```

### 4. Run Tests

```powershell
pytest -v
```

The test suite covers:
- Storage unit tests (`tests/test_store.py`): CRUD, FTS5 trigger sync, BM25 field weighting, query sanitization, tag filtering, related notes, stats.
- Security & importer unit tests (`tests/test_importer.py`): traversal/absolute path rejection, frontmatter parsing, size caps, binary skipping, idempotent deduplication, Markdown/JSON export.
- End-to-end MCP protocol tests (`tests/test_mcp_integration.py`): full JSON-RPC round-trips over `ClientSession` verifying tool annotations, structured outputs, resource/template reads, prompt rendering, and `isError=True` error propagation.

## Connect to an MCP Host

Example configuration for Claude Desktop, Cursor, or VS Code MCP settings:

```json
{
  "mcpServers": {
    "knowledgevault": {
      "command": "python",
      "args": [
        "-m",
        "server.main",
        "--db-path",
        "C:/path/to/knowledgevault.db",
        "--import-root",
        "C:/path/to/your/notes"
      ]
    }
  }
}
```

*(Point `"command"` to your virtual environment's Python executable if the package is not installed globally.)*

## Configuration

Copy `.env.example` to `.env` (loaded automatically without extra dependencies; existing env vars take precedence):

| Variable | Default | Description |
| --- | --- | --- |
| `KNOWLEDGEVAULT_APP_NAME` | `KnowledgeVault MCP` | Server display name returned during MCP initialization. |
| `KNOWLEDGEVAULT_LOG_LEVEL` | `INFO` | Logging level (always emitted to `stderr`). |
| `KNOWLEDGEVAULT_DB_PATH` | `data/knowledgevault.db` | SQLite database file path (supports `:memory:`). |
| `KNOWLEDGEVAULT_IMPORT_ROOT` | `sample_notes` | Sandboxed root directory for `import_markdown_files`. |
| `KNOWLEDGEVAULT_MAX_IMPORT_BYTES` | `1048576` | Max file size allowed during ingestion (1 MiB). |

## Project Structure

```text
knowledgevault-mcp/
├── client/
│   ├── __init__.py
│   └── main.py                 # stdio MCP demo client with capability discovery
├── server/
│   ├── __init__.py
│   ├── config.py               # env + lightweight .env settings loader
│   ├── importer.py             # sandboxed Markdown/txt importer & vault exporter
│   ├── logging_config.py       # stderr-only logging configuration
│   ├── main.py                 # FastMCP server (tools, resources, prompts, CLI)
│   ├── models.py               # Pydantic schemas for structured MCP outputs
│   └── store.py                # thread-safe SQLite + FTS5 BM25 storage engine
├── sample_notes/               # seed notes on MCP, agent memory, and FTS5 search
├── tests/
│   ├── test_importer.py        # security, frontmatter, dedup, and export tests
│   ├── test_mcp_integration.py # end-to-end ClientSession protocol tests
│   └── test_store.py           # FTS5 sync, ranking, CRUD, and stats tests
├── .env.example
├── .gitignore
├── pyproject.toml
├── README.md
└── requirements.txt
```

## Interview Talking Points

- **Why all 3 MCP primitives?** Tools handle actions (`search_notes`, `create_note`), Resources provide cheap read-only context (`vault://notes/index`, `vault://notes/{note_id}`), and Prompts encode repeatable workflows (`synthesize_topic`, `capture_adr`) instead of leaving orchestration to ad-hoc user prompts.
- **Why SQLite FTS5 instead of a vector DB?** Zero infra, exact matching for identifiers/error codes, Porter stemming, and transparent BM25 weights (title > tags > body). When semantic paraphrase recall becomes a bottleneck, the clean next step is layering embeddings + Reciprocal Rank Fusion (RRF) on top.
- **Why `ToolAnnotations`?** Marking `delete_note` as `destructiveHint=True` and queries as `readOnlyHint=True` lets MCP hosts auto-allow safe reads while gating destructive writes behind human-in-the-loop confirmation.
- **Why `stderr`-only logging?** Over `stdio` transport, `stdout` *is* the JSON-RPC wire. A single stray `print()` or log line breaks protocol parsing.
- **How does local vs. remote deployment differ?** `stdio` is ideal for single-user desktop hosts (no open ports, host manages subprocess lifecycle). `streamable-http` enables shared/remote agent services and would add OAuth/token auth, TLS, and stricter rate limits in production.
