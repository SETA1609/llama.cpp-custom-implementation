# MCP server: let frontier models delegate tasks to the local llama-server

`tools/mcp-server/` adds a small MCP server (`llama-mcp-server`). With it, a local coding agent (Claude Code, Grok Build, Cursor, Antigravity or any other MCP client) can hand self-contained coding and implementation tasks to the model that runs on your own machine, and get the answer back as a tool result.

It is a thin bridge. It speaks MCP to the caller and the OpenAI-compatible `POST /v1/chat/completions` to a running `llama-server`. It does not run shell commands and does not read or write files.

## What already exists in this fork, and why a separate server

Checked in `tools/server/` before writing this:

- `llama-server` is an MCP **client**. `--mcp-servers-config` / `--mcp-servers-json` start stdio MCP servers and offer their tools to the local model (`tools/server/server-mcp.cpp`, README section "MCP servers"). `--ui-mcp-proxy` is a CORS proxy for Llama Chat. None of this exposes the local model **as** an MCP server, which is what frontier models need here.
- `llama-server` also serves an Anthropic-compatible `POST /v1/messages` (and `/v1/messages/count_tokens`) next to the OpenAI-compatible routes (`tools/server/server.cpp`). That lets Anthropic-API clients use the local model directly, for example Claude Code with `ANTHROPIC_BASE_URL` pointed at `llama-server`. But it replaces Claude with the local model. It does not let Claude delegate to it.

So the bridge is a separate, additive Python package. It changes no C++ code and no CMake files, so upstream merges stay conflict-free.

## Architecture

```mermaid
flowchart LR
    subgraph geekom["Geekom A9 Max (Radeon 890M)"]
        clients["Claude Code / Grok Build /<br/>Cursor / Antigravity"]
        mcp["llama-mcp-server<br/>(child process, stdio)<br/>limits"]
        llama["llama-server (Vulkan)<br/>127.0.0.1:8080<br/>Qwen3.6-35B-A3B"]
    end
    other["Agent on another machine"]
    clients -- "stdin / stdout" --> mcp
    other -- "ssh geekom llama-mcp-server" --> mcp
    mcp -- "POST /v1/chat/completions" --> llama
```

The only transport is stdio. The MCP client starts `llama-mcp-server` as a child process and talks to it over stdin and stdout, so the bridge opens no port and needs no token. It exits when the client exits. From another machine, use SSH as the command (see below), so nothing is exposed beyond SSH.

There is no HTTP transport on purpose. Cloud-side callers (the Anthropic API MCP connector, xAI remote MCP tools, claude.ai connectors) can only reach a public HTTPS URL, which would put the GPU on the internet behind one token. Add that as a separate change if it is ever needed.

## Tools

| Tool | What it does |
| --- | --- |
| `delegate_task` | Main tool. Arguments: `task` (required), `context`, `files` (list of `{path, content}`), `system_prompt`, `max_tokens`, `temperature`, `thinking`. Builds one prompt (task, context, files in fenced blocks) with a default "careful engineer" system prompt and returns `content`, `reasoning_content` (if the model produced any), `finish_reason`, `model`, `usage`, `timings` (llama-server's speed numbers) and `elapsed_s`. |
| `chat` | Raw pass-through of a list of `{role, content}` text messages, with the same options. |
| `list_models` | Proxy of `GET /v1/models`. |
| `health` | Proxy of `GET /health`. Returns `ok: false` instead of an error when llama-server is down. |

`thinking` sets `chat_template_kwargs.enable_thinking` on the request. This fork's server merges per-request `chat_template_kwargs` and reads `enable_thinking` as a boolean (`tools/server/server-common.cpp`). It only has an effect when the model's chat template uses that variable, as the Qwen3.x templates do. Leave it unset to keep the server default (`--reasoning`). For short coding tasks, `thinking: false` is much faster on the 890M.

Errors (input too large, llama-server down, HTTP error) come back as MCP tool results with `isError: true`, so the calling model sees the message and can react.

## Setup

### 1. Run llama-server for delegation

Reuse the 890M defaults from [plans/amd-890m-vulkan-and-zig-build.md](plans/amd-890m-vulkan-and-zig-build.md), with two slots so two delegations can run at once:

```bash
./build/bin/llama-server \
    -m ~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf \
    -ngl 99 --flash-attn on \
    --cache-type-k q8_0 --cache-type-v q8_0 \
    -c 65536 -np 2 --kv-unified \
    --jinja \
    --host 127.0.0.1 --port 8080
```

- `--jinja` is needed for the model's chat template (and its `enable_thinking` switch).
- `-np 2` gives two server slots. `--kv-unified` lets the slots share one KV pool instead of splitting `-c` evenly, so one long task can use more of it. The KV cache for this model is small (about 0.66 GiB for 64k at q8_0, see the plan), so 64k total is cheap. Two parallel requests share the same memory bandwidth, so each one is slower than a single request.
- Keep `llama-server` on `127.0.0.1`. Only the MCP server talks to it, on the same machine. If you add `--api-key`, set the same value in `LLAMA_MCP_LLAMA_API_KEY`.
- With `scripts/amd-890m/run-server.sh` you can pass the extra flags as arguments: `MODEL=... scripts/amd-890m/run-server.sh -c 65536 -np 2 --kv-unified` (a repeated flag such as `-c` should override the earlier value; check the startup log).

### 2. Install the MCP server

Arch-based systems such as Omarchy do not allow `pip install` into the system Python (PEP 668), so use `uv` or a venv.

```bash
# option A: uv (sudo pacman -S uv), puts llama-mcp-server in ~/.local/bin
uv tool install --editable tools/mcp-server

# option B: venv, the binary is tools/mcp-server/.venv/bin/llama-mcp-server
cd tools/mcp-server
python -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q   # runs against a fake llama-server, no model needed
```

The client configs below use `llama-mcp-server` as the command. With a venv, or if `~/.local/bin` is not on the `PATH` the client sees, use the full path instead.

Requires Python 3.10 or newer and the official MCP Python SDK 2.x (`mcp>=2.3,<3`). The SDK renamed `FastMCP` to `MCPServer` in 2.x, which this code uses.

### 3. Configuration

All settings are environment variables. The main ones also have CLI flags (`llama-mcp-server --help`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `LLAMA_MCP_BASE_URL` | `http://127.0.0.1:8080` | llama-server URL |
| `LLAMA_MCP_MODEL` | empty | `model` field sent to llama-server. Only needed in router mode with several models. |
| `LLAMA_MCP_LLAMA_API_KEY` | empty | Sent as `Authorization: Bearer` to llama-server if it uses `--api-key` |
| `LLAMA_MCP_MAX_CONCURRENCY` | `2` | Max requests to llama-server at the same time (match `-np`). Extra calls wait. |
| `LLAMA_MCP_TIMEOUT` | `600` | Seconds to wait for llama-server |
| `LLAMA_MCP_MAX_INPUT_CHARS` | `200000` | Reject larger prompts. About 50k tokens of code. |
| `LLAMA_MCP_DEFAULT_MAX_TOKENS` / `LLAMA_MCP_MAX_TOKENS_CAP` | `2048` / `16384` | Default and upper limit for `max_tokens` |

## Connect an MCP client

Delegated tasks can take minutes on the 890M, so raise each client's tool timeout where it has one.

### Claude Code

```bash
claude mcp add --transport stdio \
    --env LLAMA_MCP_BASE_URL=http://127.0.0.1:8080 \
    llama-local -- llama-mcp-server
claude mcp get llama-local
```

Claude Code has a tool timeout: set `MCP_TOOL_TIMEOUT` (milliseconds) in the environment, or a per-server `"timeout"` field in `.mcp.json`, for example `600000`. Long answers count against `MAX_MCP_OUTPUT_TOKENS` (default 25,000 tokens). These names are from the Claude Code MCP docs (see sources).

Claude Code subagents can use the same MCP tools, so a subagent can be told to "use `delegate_task` for the boilerplate and review the result".

### Grok Build

```bash
grok mcp add llama-local -e LLAMA_MCP_BASE_URL=http://127.0.0.1:8080 -- llama-mcp-server
grok mcp doctor llama-local
```

Or in `~/.grok/config.toml`:

```toml
[mcp_servers.llama-local]
command = "llama-mcp-server"
env = { LLAMA_MCP_BASE_URL = "http://127.0.0.1:8080" }
tool_timeout_sec = 900
```

The default per-call timeout (`tool_timeout_sec`) is 6000 seconds. Grok Build also reads a project `.mcp.json` and Claude Code's `~/.claude.json`, so a server added for Claude Code may show up without extra config. stderr of a stdio server goes to `~/.grok/logs/mcp/<server>.stderr.log`.

### Cursor

`~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "llama-local": {
      "type": "stdio",
      "command": "llama-mcp-server",
      "env": { "LLAMA_MCP_BASE_URL": "http://127.0.0.1:8080" }
    }
  }
}
```

### Antigravity

`~/.gemini/config/mcp_config.json` (global) or `.agents/mcp_config.json` (workspace), or open it from the agent panel: MCP Servers, Manage MCP Servers, View raw config.

```json
{
  "mcpServers": {
    "llama-local": {
      "command": "llama-mcp-server",
      "env": { "LLAMA_MCP_BASE_URL": "http://127.0.0.1:8080" },
      "timeoutSeconds": 900
    }
  }
}
```

Set `timeoutSeconds`: the default limit is 180 seconds per tool call, which a long delegation can exceed.

### Claude Desktop

`claude_desktop_config.json` (on Linux usually `~/.config/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "llama-local": {
      "command": "llama-mcp-server",
      "env": { "LLAMA_MCP_BASE_URL": "http://127.0.0.1:8080" }
    }
  }
}
```

### From another machine, over SSH

Use `ssh` as the command. SSH carries stdin and stdout, so the bridge and `llama-server` stay bound to the Geekom. Set up key login first: the client cannot answer a password prompt.

```json
{
  "mcpServers": {
    "llama-local": {
      "command": "ssh",
      "args": ["-T", "-o", "BatchMode=yes", "geekom", "~/.local/bin/llama-mcp-server"]
    }
  }
}
```

For Claude Code: `claude mcp add --transport stdio llama-local -- ssh -T -o BatchMode=yes geekom '~/.local/bin/llama-mcp-server'`. The same `command` and `args` work in the other clients.

## Security

- **No listener.** The bridge opens no port. Only the process that started it can talk to it. Keep `llama-server` on `127.0.0.1`.
- **Remote use goes through SSH.** Do not expose `llama-server` on the network to reach it from another machine. Use the SSH command above.
- **No execution tools.** The server has no shell, file, or network tools. The local model only produces text. The caller decides what to do with it, so review delegated code before running it.
- **Limits.** Concurrency, timeout, input size and `max_tokens` caps protect the machine from a runaway agent loop.
- **Data.** Prompts go only to the local `llama-server`. The calling agent still sends the conversation, including the delegated result, to its own cloud model.

## Limitations

- The local model is slower and weaker than a frontier model. Use it for drafts, boilerplate, tests and refactors with clear specs, and let the frontier model review.
- Delegated tasks have no file system, repository or internet access. The caller must pass every file and detail. Large contexts cost prompt-processing time on the iGPU.
- Calls are blocking: no streaming and no progress updates. A long generation can hit the caller's tool timeout. Lower `max_tokens` or raise the caller's timeout.
- Text only. No images, and no tool calling by the local model through this bridge.
- `LLAMA_MCP_TIMEOUT` is the socket read timeout. A request that is cancelled by the caller keeps running on llama-server until it finishes.

## Sources and what was verified

Verified in this fork (commit `f7c9e79` plus PR #1):

- MCP client features and `/v1/messages` in `tools/server/server.cpp`, `server-mcp.cpp`, `tools/server/README.md`.
- Per-request `chat_template_kwargs.enable_thinking` handling in `tools/server/server-common.cpp`.
- `-np`, `--kv-unified`, `--api-key` in `common/arg.cpp`.

Verified by tests (`tools/mcp-server/tests`, 11 tests against a fake llama-server): tool schemas and results, the input size cap, the concurrency limit, error results, and a real MCP handshake over stdio (initialize, tools/list, tools/call) in a subprocess.

Client config formats, read on 2026-12-11, not tested with the live clients:

- Claude Code MCP: <https://code.claude.com/docs/en/mcp>
- Grok Build MCP servers: <https://docs.x.ai/build/features/mcp-servers>
- Cursor MCP: <https://cursor.com/docs/context/mcp>
- Antigravity MCP: <https://antigravity.google/docs/mcp>

Not verified:

- A run against a real `llama-server` with Qwen3.6-35B-A3B.
- The client configs above in the live clients, and the SSH command on your network.
