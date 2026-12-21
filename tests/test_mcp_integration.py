"""End-to-end MCP protocol integration tests using an in-memory ClientSession."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import AnyUrl

from server.config import Settings
from server.main import create_server


def _build_test_settings(tmp_path: Path) -> Settings:
    import_dir = tmp_path / "notes"
    import_dir.mkdir()
    (import_dir / "mcp_notes.md").write_text(
        "---\n"
        "title: MCP Security Design\n"
        "tags: [mcp, security]\n"
        "---\n\n"
        "# MCP Security Design\n"
        "Always validate inputs, sandbox filesystem paths, and annotate destructive tools.\n",
        encoding="utf-8",
    )
    return Settings(
        app_name="KnowledgeVault Test",
        log_level="WARNING",
        db_path=tmp_path / "test_vault.db",
        import_root=import_dir,
        max_import_bytes=65_536,
    )


@pytest.mark.anyio
async def test_mcp_discovery_and_annotations(tmp_path: Path) -> None:
    server = create_server(_build_test_settings(tmp_path))

    async with create_connected_server_and_client_session(server) as session:
        tools = (await session.list_tools()).tools
        by_name = {tool.name: tool for tool in tools}
        assert len(by_name) == 10
        assert by_name["search_notes"].annotations is not None
        assert by_name["search_notes"].annotations.readOnlyHint is True
        assert by_name["delete_note"].annotations is not None
        assert by_name["delete_note"].annotations.destructiveHint is True
        assert by_name["import_markdown_files"].annotations is not None
        assert by_name["import_markdown_files"].annotations.idempotentHint is True

        resources = (await session.list_resources()).resources
        resource_uris = {str(item.uri) for item in resources}
        assert resource_uris == {"vault://notes/index", "vault://tags", "vault://stats"}

        templates = (await session.list_resource_templates()).resourceTemplates
        template_uris = {item.uriTemplate for item in templates}
        assert template_uris == {"vault://notes/{note_id}", "vault://tags/{tag}"}

        prompts = (await session.list_prompts()).prompts
        prompt_names = {item.name for item in prompts}
        assert prompt_names == {
            "synthesize_topic",
            "capture_adr",
            "audit_knowledge_base",
            "interview_brief",
        }


@pytest.mark.anyio
async def test_mcp_tools_resources_prompts_round_trip(tmp_path: Path) -> None:
    server = create_server(_build_test_settings(tmp_path))

    async with create_connected_server_and_client_session(server) as session:
        # 1. Create a note over MCP
        create_res = await session.call_tool(
            "create_note",
            arguments={
                "title": "Agent Loop Checklists",
                "content": "Bound retries, log tool errors, and verify structured outputs.",
                "tags": ["agents", "mcp"],
            },
        )
        assert create_res.isError is False
        assert create_res.structuredContent is not None
        note_id = create_res.structuredContent["id"]

        # 2. Import Markdown files (and re-run to confirm idempotency)
        import_first = await session.call_tool("import_markdown_files", arguments={})
        assert import_first.isError is False
        assert import_first.structuredContent["imported_count"] == 1

        import_second = await session.call_tool("import_markdown_files", arguments={})
        assert import_second.isError is False
        assert import_second.structuredContent["imported_count"] == 0
        assert import_second.structuredContent["skipped_duplicate_count"] == 1

        # 3. Search over MCP
        search_res = await session.call_tool(
            "search_notes",
            arguments={"query": "sandbox filesystem"},
        )
        assert search_res.isError is False
        hits = search_res.structuredContent["result"]
        assert len(hits) == 1
        assert hits[0]["title"] == "MCP Security Design"

        # 4. Find related notes
        related_res = await session.call_tool(
            "find_related_notes",
            arguments={"note_id": note_id},
        )
        assert related_res.isError is False
        related = related_res.structuredContent["result"]
        assert len(related) == 1
        assert related[0]["shared_tags"] == ["mcp"]

        # 5. Read static and templated resources
        stats_raw = await session.read_resource(AnyUrl("vault://stats"))
        stats_data = json.loads(stats_raw.contents[0].text)
        assert stats_data["total_notes"] == 2

        note_md = await session.read_resource(AnyUrl(f"vault://notes/{note_id}"))
        assert "# Agent Loop Checklists" in note_md.contents[0].text

        tag_raw = await session.read_resource(AnyUrl("vault://tags/security"))
        tag_items = json.loads(tag_raw.contents[0].text)
        assert len(tag_items) == 1

        # 6. Render prompt
        prompt = await session.get_prompt(
            "synthesize_topic",
            arguments={"topic": "MCP security"},
        )
        assert len(prompt.messages) == 1
        assert "MCP security" in prompt.messages[0].content.text

        # 7. Export vault
        export_res = await session.call_tool(
            "export_vault",
            arguments={"format": "json", "filename": "snapshot.json"},
        )
        assert export_res.isError is False
        assert export_res.structuredContent["note_count"] == 2
        assert Path(export_res.structuredContent["output_path"]).is_file()

        # 8. Delete note
        del_res = await session.call_tool("delete_note", arguments={"note_id": note_id})
        assert del_res.isError is False
        assert del_res.structuredContent["deleted"] is True


@pytest.mark.anyio
async def test_mcp_error_handling(tmp_path: Path) -> None:
    server = create_server(_build_test_settings(tmp_path))

    async with create_connected_server_and_client_session(server) as session:
        missing = await session.call_tool("get_note", arguments={"note_id": "note-missing"})
        assert missing.isError is True

        bad_query = await session.call_tool("search_notes", arguments={"query": "!!!"})
        assert bad_query.isError is True

        traversal = await session.call_tool(
            "import_markdown_files",
            arguments={"subdir": "../outside"},
        )
        assert traversal.isError is True
