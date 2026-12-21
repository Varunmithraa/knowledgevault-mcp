"""Interactive demo client for KnowledgeVault MCP over stdio transport.

Demonstrates full MCP lifecycle discovery and invocation:
- Server initialization and capability negotiation
- Listing tools (with behavioral annotations), resources, templates, and prompts
- Invoking tools with ``result.isError`` checking and structured output handling
- Reading static and templated URI resources
- Rendering a reusable MCP prompt template
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

from server.logging_config import configure_logging


def _format_annotations(tool: types.Tool) -> str:
    """Format key MCP ToolAnnotations for readable console output."""

    ann = tool.annotations
    if ann is None:
        return "none"

    flags: list[str] = []
    if ann.readOnlyHint:
        flags.append("read-only")
    if ann.destructiveHint:
        flags.append("destructive")
    if ann.idempotentHint:
        flags.append("idempotent")
    return ", ".join(flags) if flags else "write"


def _extract_payload(result: types.CallToolResult) -> Any:
    """Extract structured JSON content if present, otherwise text blocks."""

    if result.structuredContent is not None:
        return result.structuredContent

    texts = [
        item.text for item in result.content if isinstance(item, types.TextContent)
    ]
    if not texts:
        return "<empty>"
    joined = "\n".join(texts)
    try:
        return json.loads(joined)
    except json.JSONDecodeError:
        return joined


def _print_result(label: str, result: types.CallToolResult) -> Any:
    """Print a tool call result while explicitly handling ``isError``."""

    payload = _extract_payload(result)
    status = "ERROR" if result.isError else "OK"
    print(f"  [{status}] {label}:")
    if isinstance(payload, (dict, list)):
        print("    " + json.dumps(payload, indent=2).replace("\n", "\n    "))
    else:
        print(f"    {payload}")
    return payload


def _build_server_params(db_path: str | None, import_root: str | None) -> StdioServerParameters:
    """Construct stdio launch parameters for the local MCP server subprocess."""

    args = ["-m", "server.main", "--transport", "stdio"]
    if db_path:
        args.extend(["--db-path", db_path])
    if import_root:
        args.extend(["--import-root", import_root])

    return StdioServerParameters(
        command=sys.executable,
        args=args,
        env=dict(os.environ),
    )


async def run_demo(db_path: str | None = None, import_root: str | None = None) -> None:
    """Connect over stdio, inspect MCP capabilities, and run a guided demo."""

    server_params = _build_server_params(db_path, import_root)

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_result = await session.initialize()
            print(f"Connected to: {init_result.serverInfo.name} v{init_result.serverInfo.version}")

            tools_resp = await session.list_tools()
            print(f"\nTools ({len(tools_resp.tools)}):")
            for tool in tools_resp.tools:
                print(f"  - {tool.name} [{_format_annotations(tool)}]")

            resources_resp = await session.list_resources()
            print(f"\nResources ({len(resources_resp.resources)}):")
            for res in resources_resp.resources:
                print(f"  - {res.uri}: {res.description}")

            templates_resp = await session.list_resource_templates()
            print(f"\nResource Templates ({len(templates_resp.resourceTemplates)}):")
            for tpl in templates_resp.resourceTemplates:
                print(f"  - {tpl.uriTemplate}: {tpl.description}")

            prompts_resp = await session.list_prompts()
            print(f"\nPrompts ({len(prompts_resp.prompts)}):")
            for prompt in prompts_resp.prompts:
                print(f"  - {prompt.name}: {prompt.description}")

            print("\nRunning end-to-end MCP demo:")
            import_res = await session.call_tool("import_markdown_files", arguments={})
            _print_result("import_markdown_files", import_res)

            search_res = await session.call_tool(
                "search_notes",
                arguments={"query": "bm25 search", "limit": 3},
            )
            search_payload = _print_result("search_notes('bm25 search')", search_res)

            hits = (
                search_payload.get("result", [])
                if isinstance(search_payload, dict)
                else search_payload
            )
            if isinstance(hits, list) and hits:
                top_id = hits[0]["id"]
                related_res = await session.call_tool(
                    "find_related_notes",
                    arguments={"note_id": top_id},
                )
                _print_result(f"find_related_notes('{top_id}')", related_res)

                note_resource = await session.read_resource(AnyUrl(f"vault://notes/{top_id}"))
                first_block = note_resource.contents[0]
                preview = (
                    first_block.text.splitlines()[:6]
                    if isinstance(first_block, types.TextResourceContents)
                    else []
                )
                print(f"\n  [OK] read_resource('vault://notes/{top_id}') preview:")
                for line in preview:
                    print(f"    {line}")

            stats_resource = await session.read_resource(AnyUrl("vault://stats"))
            stats_block = stats_resource.contents[0]
            if isinstance(stats_block, types.TextResourceContents):
                print("\n  [OK] read_resource('vault://stats'):")
                print("    " + stats_block.text.replace("\n", "\n    "))

            prompt_resp = await session.get_prompt(
                "synthesize_topic",
                arguments={"topic": "MCP memory"},
            )
            print(f"\n  [OK] get_prompt('synthesize_topic') messages: {len(prompt_resp.messages)}")

            # Verify structured error propagation over MCP.
            missing_res = await session.call_tool(
                "get_note",
                arguments={"note_id": "note-does-not-exist"},
            )
            _print_result("get_note('note-does-not-exist') [expected error]", missing_res)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the demo client."""

    parser = argparse.ArgumentParser(description="KnowledgeVault MCP stdio demo client.")
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite DB (defaults to a temporary database for clean demos).",
    )
    parser.add_argument(
        "--import-root",
        default=None,
        help="Optional override for the Markdown import directory.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """Run the KnowledgeVault MCP client demo."""

    configure_logging("WARNING")
    args = parse_args(argv)

    if args.db_path:
        asyncio.run(run_demo(db_path=args.db_path, import_root=args.import_root))
        return

    with tempfile.TemporaryDirectory(prefix="knowledgevault_demo_") as tmp_dir:
        temp_db = str(Path(tmp_dir) / "demo.db")
        asyncio.run(run_demo(db_path=temp_db, import_root=args.import_root))


if __name__ == "__main__":
    main()
