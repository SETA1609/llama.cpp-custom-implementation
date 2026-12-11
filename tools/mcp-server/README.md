# llama-mcp-server

An MCP server that lets frontier models (Claude, Grok and others) delegate self-contained coding tasks to a local `llama-server` and get the answer back.

It is a thin bridge: MCP tools in, `POST /v1/chat/completions` out. It runs no shell commands and touches no files.

Full guide (architecture, Claude Code, Claude Desktop, Anthropic API, xAI API, security): [docs/mcp-server.md](../../docs/mcp-server.md)

```bash
cd tools/mcp-server
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
python -m pytest -q

# stdio (Claude Code, Claude Desktop)
LLAMA_MCP_BASE_URL=http://127.0.0.1:8080 llama-mcp-server

# Streamable HTTP on 127.0.0.1:8765/mcp (for API connectors through a tunnel)
export LLAMA_MCP_TOKEN="$(openssl rand -hex 32)"
llama-mcp-server --transport http
```

Tools: `delegate_task`, `chat`, `list_models`, `health`.
