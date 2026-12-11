# llama-mcp-server

An MCP server (stdio) that lets local coding agents (Claude Code, Grok Build, Cursor, Antigravity and others) delegate self-contained coding tasks to a local `llama-server` and get the answer back.

It is a thin bridge: MCP tools in, `POST /v1/chat/completions` out. It runs no shell commands and touches no files.

Full guide (architecture, client configs, SSH, security): [docs/mcp-server.md](../../docs/mcp-server.md)

```bash
uv tool install --editable tools/mcp-server   # or a venv, see the guide

cd tools/mcp-server
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q

# the MCP client starts it; example for Claude Code
claude mcp add --transport stdio --env LLAMA_MCP_BASE_URL=http://127.0.0.1:8080 llama-local -- llama-mcp-server
```

Tools: `delegate_task`, `chat`, `list_models`, `health`.
