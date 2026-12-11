# MCP server: let frontier models delegate tasks to the local llama-server

`tools/mcp-server/` adds a small MCP server (`llama-mcp-server`). With it, Claude, Grok or any other MCP-capable model or agent harness can hand self-contained coding and implementation tasks to the model that runs on your own machine, and get the answer back as a tool result.

It is a thin bridge. It speaks MCP to the caller and the OpenAI-compatible `POST /v1/chat/completions` to a running `llama-server`. It does not run shell commands and does not read or write files.

## What already exists in this fork, and why a separate server

Checked in `tools/server/` before writing this:

- `llama-server` is an MCP **client**. `--mcp-servers-config` / `--mcp-servers-json` start stdio MCP servers and offer their tools to the local model (`tools/server/server-mcp.cpp`, README section "MCP servers"). `--ui-mcp-proxy` is a CORS proxy for Llama Chat. None of this exposes the local model **as** an MCP server, which is what frontier models need here.
- `llama-server` also serves an Anthropic-compatible `POST /v1/messages` (and `/v1/messages/count_tokens`) next to the OpenAI-compatible routes (`tools/server/server.cpp`). That lets Anthropic-API clients use the local model directly, for example Claude Code with `ANTHROPIC_BASE_URL` pointed at `llama-server`. But it replaces Claude with the local model. It does not let Claude delegate to it.

So the bridge is a separate, additive Python package. It changes no C++ code and no CMake files, so upstream merges stay conflict-free.

## Architecture

```mermaid
flowchart LR
    subgraph cloud["Frontier model side"]
        claude_api["Anthropic Messages API<br/>(MCP connector)"]
        xai_api["xAI Responses API<br/>(remote MCP tool)"]
    end
    subgraph laptop["Your workstation"]
        cc["Claude Code / Claude Desktop<br/>/ local agent harness"]
    end
    subgraph geekom["Geekom A9 Max (Radeon 890M)"]
        tunnel["HTTPS tunnel<br/>(cloudflared / tailscale funnel)"]
        mcp["llama-mcp-server<br/>127.0.0.1:8765/mcp<br/>bearer token, limits"]
        llama["llama-server (Vulkan)<br/>127.0.0.1:8080<br/>Qwen3.6-35B-A3B"]
    end
    claude_api -- "Streamable HTTP + token" --> tunnel
    xai_api -- "Streamable HTTP + token" --> tunnel
    tunnel --> mcp
    cc -- "stdio (same machine)<br/>or HTTP + token" --> mcp
    mcp -- "POST /v1/chat/completions" --> llama
```

Two transports:

| Transport | For | Notes |
| --- | --- | --- |
| stdio (default) | Claude Code, Claude Desktop, any local agent on the same machine | The client starts the process. No network listener, no token needed. |
| Streamable HTTP (`--transport http`) | Anthropic API MCP connector, xAI remote MCP, Claude Code on another machine | Stateless JSON responses at `/mcp`. Requires `LLAMA_MCP_TOKEN`. Binds to `127.0.0.1`; reach it from the internet only through a tunnel you run. |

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
- Keep `llama-server` on `127.0.0.1`. Only the MCP server talks to it. If you add `--api-key`, set the same value in `LLAMA_MCP_LLAMA_API_KEY`.
- With `scripts/amd-890m/run-server.sh` you can pass the extra flags as arguments: `MODEL=... scripts/amd-890m/run-server.sh -c 65536 -np 2 --kv-unified` (a repeated flag such as `-c` should override the earlier value; check the startup log).

### 2. Install the MCP server

```bash
cd tools/mcp-server
python -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
python -m pytest -q        # runs against a fake llama-server, no model needed
```

Requires Python 3.10 or newer and the official MCP Python SDK 2.x (`mcp>=2.3,<3`). The SDK renamed `FastMCP` to `MCPServer` in 2.x, which this code uses.

### 3. Configuration

All settings are environment variables. The main ones also have CLI flags (`llama-mcp-server --help`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `LLAMA_MCP_BASE_URL` | `http://127.0.0.1:8080` | llama-server URL |
| `LLAMA_MCP_MODEL` | empty | `model` field sent to llama-server. Only needed in router mode with several models. |
| `LLAMA_MCP_LLAMA_API_KEY` | empty | Sent as `Authorization: Bearer` to llama-server if it uses `--api-key` |
| `LLAMA_MCP_TOKEN` | empty | Required for `--transport http`, at least 24 characters |
| `LLAMA_MCP_HOST` / `LLAMA_MCP_PORT` / `LLAMA_MCP_PATH` | `127.0.0.1` / `8765` / `/mcp` | HTTP listener |
| `LLAMA_MCP_ALLOWED_HOSTS` | empty | Comma-separated extra `Host` header values, for example your tunnel hostname. Needed because DNS rebinding protection is on. |
| `LLAMA_MCP_MAX_CONCURRENCY` | `2` | Max requests to llama-server at the same time (match `-np`). Extra calls wait. |
| `LLAMA_MCP_TIMEOUT` | `600` | Seconds to wait for llama-server |
| `LLAMA_MCP_MAX_INPUT_CHARS` | `200000` | Reject larger prompts. About 50k tokens of code. |
| `LLAMA_MCP_DEFAULT_MAX_TOKENS` / `LLAMA_MCP_MAX_TOKENS_CAP` | `2048` / `16384` | Default and upper limit for `max_tokens` |

## Connect a frontier model

### Claude Code (stdio, same machine)

```bash
claude mcp add --transport stdio \
    --env LLAMA_MCP_BASE_URL=http://127.0.0.1:8080 \
    llama-local -- /path/to/llama.cpp/tools/mcp-server/.venv/bin/llama-mcp-server
claude mcp get llama-local
```

Delegated tasks can take minutes on the 890M. Claude Code has a tool timeout: set `MCP_TOOL_TIMEOUT` (milliseconds) in the environment, or a per-server `"timeout"` field in `.mcp.json`, for example `600000`. Long answers count against `MAX_MCP_OUTPUT_TOKENS` (default 25,000 tokens). These names are from the Claude Code MCP docs (see sources).

Claude Code subagents can use the same MCP tools, so a subagent can be told to "use `delegate_task` for the boilerplate and review the result".

### Claude Code (HTTP, from another machine)

Start the HTTP transport on the Geekom, reach it over your LAN, VPN or tunnel, then:

```bash
claude mcp add --transport http llama-local https://<your-host>/mcp \
    --header "Authorization: Bearer $LLAMA_MCP_TOKEN"
```

### Claude Desktop

`claude_desktop_config.json` (on Linux usually `~/.config/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "llama-local": {
      "command": "/path/to/llama.cpp/tools/mcp-server/.venv/bin/llama-mcp-server",
      "args": ["--transport", "stdio"],
      "env": {
        "LLAMA_MCP_BASE_URL": "http://127.0.0.1:8080"
      }
    }
  }
}
```

### Expose the HTTP endpoint for API connectors

The Anthropic and xAI APIs call your MCP server from their own cloud, so it needs a public HTTPS URL. Keep both servers on `127.0.0.1` and put a tunnel in front:

```bash
export LLAMA_MCP_TOKEN="$(openssl rand -hex 32)"

# option A: Cloudflare quick tunnel, prints a https://<random>.trycloudflare.com URL
cloudflared tunnel --url http://127.0.0.1:8765

# option B: Tailscale Funnel (check `tailscale funnel --help` for your version)
tailscale funnel 8765

# then start the MCP server with the tunnel hostname allowed
LLAMA_MCP_ALLOWED_HOSTS=<random>.trycloudflare.com llama-mcp-server --transport http
```

Check the endpoint (expect `401` without the token, `200` with it):

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://<host>/mcp
curl -s https://<host>/mcp -H "Authorization: Bearer $LLAMA_MCP_TOKEN" \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```

### Anthropic Messages API (MCP connector)

From the Anthropic docs (see sources): pass `mcp_servers` (each `type: "url"`, `url` starting with `https://`, `name`, optional `authorization_token`) and one matching `{"type": "mcp_toolset", "mcp_server_name": ...}` in `tools`, with the beta header `mcp-client-2025-11-20` (`mcp-client-2026-09-15` is the newer variant that adds tool-list pinning). Only tool calls are supported, and only remote Streamable HTTP or SSE servers, not stdio. Results come back as `mcp_tool_use` and `mcp_tool_result` content blocks.

```bash
curl https://api.anthropic.com/v1/messages \
    -H "x-api-key: $ANTHROPIC_API_KEY" \
    -H "anthropic-version: 2023-06-01" \
    -H "anthropic-beta: mcp-client-2025-11-20" \
    -H "content-type: application/json" \
    -d '{
      "model": "claude-opus-5-5",
      "max_tokens": 4096,
      "mcp_servers": [{
        "type": "url",
        "url": "https://<host>/mcp",
        "name": "llama-local",
        "authorization_token": "'"$LLAMA_MCP_TOKEN"'"
      }],
      "tools": [{
        "type": "mcp_toolset",
        "mcp_server_name": "llama-local",
        "default_config": {"enabled": false},
        "configs": {"delegate_task": {"enabled": true}, "health": {"enabled": true}}
      }],
      "messages": [{"role": "user", "content": "Use delegate_task to write a Python function that parses ISO 8601 durations, with tests. Then review the result."}]
    }'
```

Python:

```python
import os
import anthropic

client = anthropic.Anthropic()
resp = client.beta.messages.create(
    model="claude-opus-5-5",
    max_tokens=4096,
    betas=["mcp-client-2025-11-20"],
    mcp_servers=[{
        "type": "url",
        "url": "https://<host>/mcp",
        "name": "llama-local",
        "authorization_token": os.environ["LLAMA_MCP_TOKEN"],
    }],
    tools=[{"type": "mcp_toolset", "mcp_server_name": "llama-local"}],
    messages=[{"role": "user", "content": "Delegate a first draft of a CSV-to-JSON converter to the local model, then review it."}],
)
print(resp.content)
```

The docs describe `authorization_token` as an OAuth bearer token. The server accepts the token with or without the `Bearer ` prefix, so a static token works either way. Not tested against the live API.

### xAI Grok API (remote MCP tool)

From the xAI docs (see sources): add a tool with `"type": "mcp"` to a Responses API request (`POST https://api.x.ai/v1/responses`). Fields: `server_url` (required, Streamable HTTP or SSE only), `server_label` (required, used to prefix tool names), `server_description`, `allowed_tools`, `authorization` (a token set in the `Authorization` header of requests to the MCP server) and `headers`. The xAI SDK names two of them differently: `allowed_tool_names` and `extra_headers`. `require_approval` and `connector_id` from the OpenAI Responses API are not supported. xAI runs the tool calls itself, and they show up as `mcp_call` output items.

```bash
curl https://api.x.ai/v1/responses \
    -H "Content-Type: application/json" \
    -H "Authorization: Bearer $XAI_API_KEY" \
    -d '{
      "model": "grok-4.7",
      "input": [{"role": "user", "content": "Use the local model to draft a Go HTTP middleware that logs request duration, then review it."}],
      "tools": [{
        "type": "mcp",
        "server_url": "https://<host>/mcp",
        "server_label": "llama_local",
        "server_description": "Local llama.cpp model for delegated coding tasks",
        "allowed_tools": ["delegate_task", "health"],
        "authorization": "'"$LLAMA_MCP_TOKEN"'"
      }]
    }'
```

Python with the xAI SDK:

```python
import os
from xai_sdk import Client
from xai_sdk.chat import user
from xai_sdk.tools import mcp

client = Client(api_key=os.environ["XAI_API_KEY"])
chat = client.chat.create(
    model="grok-4.7",
    tools=[mcp(
        server_url="https://<host>/mcp",
        server_label="llama_local",
        allowed_tool_names=["delegate_task", "health"],
        authorization=os.environ["LLAMA_MCP_TOKEN"],
    )],
)
chat.append(user("Delegate a first draft of a Rust CLI argument parser to the local model."))
print(chat.sample().content)
```

The docs do not say whether `authorization` gets a `Bearer ` prefix. The server accepts both forms. Model names change often: use a current one from your xAI console. Not tested against the live API.

### Fallback: plain function calling (caller runs the tool)

If the remote connector cannot reach your machine (no tunnel), or you run your own agent loop, declare `delegate_task` as a normal function tool and run it yourself. The harness then calls the local model, either through this MCP server (any MCP client library) or directly with the same prompt builder:

```python
# harness-side executor, reusing the bridge code without MCP
import anyio
from llama_mcp_server.backend import LlamaBackend
from llama_mcp_server.config import Settings
from llama_mcp_server.server import FileInput, build_task_messages

backend = LlamaBackend(Settings.from_env())

def run_delegate_task(args: dict) -> dict:
    files = [FileInput(**f) for f in args.get("files") or []]
    messages = build_task_messages(args["task"], args.get("context"), files, args.get("system_prompt"))
    return anyio.run(lambda: backend.chat(messages, max_tokens=args.get("max_tokens")))
```

Tool schema, shared by both APIs:

```python
DELEGATE_SCHEMA = {
    "type": "object",
    "properties": {
        "task": {"type": "string", "description": "What to do, as clear instructions"},
        "context": {"type": "string", "description": "Background, constraints, error logs"},
        "files": {"type": "array", "items": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}},
        "max_tokens": {"type": "integer"},
    },
    "required": ["task"],
}
DESCRIPTION = "Send a self-contained coding task to a local model. It cannot see files: include them."
```

Anthropic Messages API (standard tool use, no beta header): declare `{"name": "delegate_task", "description": DESCRIPTION, "input_schema": DELEGATE_SCHEMA}` in `tools`. When the response has `stop_reason: "tool_use"`, run `run_delegate_task(block.input)` for each `tool_use` block and send back a user message with `{"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(result)}`.

xAI (OpenAI-compatible Chat Completions at `https://api.x.ai/v1`): declare `{"type": "function", "function": {"name": "delegate_task", "description": DESCRIPTION, "parameters": DELEGATE_SCHEMA}}`. For each entry in `message.tool_calls`, run `run_delegate_task(json.loads(call.function.arguments))` and append `{"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)}`.

## Security

- **Token.** `--transport http` refuses to start without `LLAMA_MCP_TOKEN` (24 characters or more). Generate it with `openssl rand -hex 32`, keep it in an environment variable or a secret store, never in a repo. The token is compared in constant time. Rotate it if it leaks: anyone with it can use your GPU.
- **Bind to localhost.** Both `llama-server` and the MCP server default to `127.0.0.1`. Do not bind either to `0.0.0.0` on an untrusted network. Expose only the MCP port, and only through a tunnel.
- **Host check.** DNS rebinding protection from the MCP SDK is on. Requests with a `Host` header other than localhost or `LLAMA_MCP_ALLOWED_HOSTS` are rejected.
- **Tunnel exposure.** A quick tunnel URL is public. The token is the only gate, so treat it like a password. Prefer a tunnel with its own access control (Cloudflare Access, a Tailscale tailnet) when the caller supports it, and stop the tunnel when you do not need it.
- **No execution tools.** The server has no shell, file, or network tools. The local model only produces text. The caller decides what to do with it, so review delegated code before running it.
- **Limits.** Concurrency, timeout, input size and `max_tokens` caps protect the machine from a runaway agent loop.
- **Data.** Prompts and results pass through Anthropic or xAI when you use their API connectors. The Anthropic page marks the MCP connector as not eligible for zero data retention. Check xAI's data policy for your account.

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

Verified by tests (`tools/mcp-server/tests`, 15 tests against a fake llama-server): tool schemas and results, the input size cap, the concurrency limit, error results, a real MCP handshake over stdio (initialize, tools/list, tools/call) in a subprocess, and over Streamable HTTP with token checks and the host check.

Read on 2026-12-11, not tested against the live services:

- Anthropic MCP connector: <https://docs.claude.com/en/docs/agents-and-tools/mcp-connector>
- Claude Code MCP: <https://code.claude.com/docs/en/mcp>
- xAI Remote MCP Tools: <https://docs.x.ai/docs/guides/tools/remote-mcp-tools>

Not verified:

- A run against a real `llama-server` with Qwen3.6-35B-A3B (no build or model on the machine where this was written).
- Live calls from the Anthropic and xAI APIs: token prefix handling, their timeouts for long tool calls, and the protocol versions they negotiate.
- Tunnel commands on your setup.
