---
title: MCP Architecture Primitives
tags: [mcp, architecture, protocol]
---

# MCP Architecture Primitives

The Model Context Protocol (MCP) separates AI applications into three roles:
- **Host**: The user-facing app (Claude Desktop, VS Code, Cursor, custom agent runner).
- **Client**: Maintains a 1:1 stateful JSON-RPC session with an MCP server.
- **Server**: Exposes capabilities over a standard transport (`stdio` or `streamable-http`).

## Core Server Primitives

1. **Tools** (model-controlled): Actions with JSON Schema inputs/outputs and behavioral hints (`readOnlyHint`, `destructiveHint`, `idempotentHint`).
2. **Resources** (application-controlled): Read-only context addressed by URIs, including static URIs and parameterized URI templates.
3. **Prompts** (user-controlled): Reusable workflow templates that steer how the model combines resources and tools.

## Transport Choice

- Use **stdio** for local desktop hosts: zero open ports, subprocess lifecycle managed by the host, and all logs MUST go to `stderr`.
- Use **Streamable HTTP** for remote or multi-tenant deployments behind authentication and TLS.
