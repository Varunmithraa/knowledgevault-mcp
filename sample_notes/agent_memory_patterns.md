---
title: Agentic Memory Patterns
tags: [agents, memory, mcp]
---

# Agentic Memory Patterns

Autonomous agents benefit from separating memory into three layers:
- **Working memory**: The current context window and scratchpad tool outputs.
- **Episodic memory**: Timestamped logs of past decisions, ADRs, debugging sessions, and outcomes.
- **Semantic memory**: Curated, tagged knowledge notes indexed for fast retrieval.

## Why Tool-Backed Memory Works Well

Instead of stuffing every document into the system prompt, an MCP memory server lets the agent:
1. Inspect lightweight indexes via Resources (`vault://notes/index`).
2. Run targeted BM25 queries via `search_notes` to pull only relevant snippets.
3. Fetch full documents lazily with `get_note` or `vault://notes/{note_id}`.
4. Persist new learnings with `create_note` so context survives across sessions.
