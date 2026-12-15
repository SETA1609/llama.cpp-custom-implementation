# Plan: llama-mcp-server in Go (stdio)

Status: plan only. No code in this change. A first Python version was written and removed again in favour of this plan.

Goal: a small MCP server that lets local coding agents (Claude Code, Grok Build, Cursor, Antigravity) hand self-contained coding tasks to the local `llama-server` on the Geekom and get the answer back as a tool result. The server lists only two MCP tools, `search` and `execute`, to keep the tool list small (D10).

The machine profile, build and `llama-server` flags are in [amd-890m-vulkan-and-zig-build.md](amd-890m-vulkan-and-zig-build.md). This plan only adds the MCP bridge on top.

## 1. What already exists, and why a bridge is needed

Checked in `tools/server/`:

- `llama-server` is an MCP client (`--mcp-servers-config`, `--mcp-servers-json`, `tools/server/server-mcp.cpp`). It gives MCP tools to the local model. It does not expose the local model as an MCP server.
- `llama-server` serves `POST /v1/messages` (Anthropic format). Claude Code can point `ANTHROPIC_BASE_URL` at it, but that replaces Claude with the local model. It does not let Claude delegate to it.

So the agents need a separate MCP server that forwards a tool call to `POST /v1/chat/completions`.

## 2. Target setup

| Item | Value |
| --- | --- |
| Machine | Geekom A9 Max 2026, Ryzen AI 9 HX 470, Radeon 890M (gfx1150), 32 GB DDR5-5600 UMA, 16 GB iGPU carve-out |
| OS | Omarchy (Arch based, Hyprland, systemd) |
| Model | Qwen3.6-35B-A3B `UD-Q4_K_XL`, Vulkan build, `-ngl 99 --flash-attn on`, q8_0 KV |
| llama-server | `127.0.0.1:8080`, `-np 2 --kv-unified -c 65536 --jinja` for delegation |
| MCP clients | Claude Code, Grok Build, Cursor, Antigravity, all on the Geekom; any of them on another machine through SSH |

## 3. Architecture decisions

### D1. stdio only, no HTTP transport

Every client above can start a local stdio MCP server. The client starts the bridge as a child process and talks over stdin and stdout.

- No port, no token, no tunnel, no Host checks. The GPU is never reachable from the network.
- The bridge exits with its client. No service to manage.
- Another machine uses `ssh geekom llama-mcp-server` as the command. SSH carries stdio, so nothing new is exposed.

Cloud-side callers (Anthropic API MCP connector, xAI remote MCP tools, claude.ai connectors) need a public HTTPS URL and are out of scope. If they are ever needed, that is a separate plan with its own security review.

### D2. Go, not Python

With stdio, every open client runs its own copy of the bridge. Four clients means four processes, so start time, memory and install friction matter more than in a single shared server.

| | Python version (measured) | Go (expected, check in phase 3) |
| --- | --- | --- |
| Start time | 0.55 to 0.7 s to import | a few ms |
| Memory per process | about 58 MB RSS | about 10 to 15 MB |
| Install | venv or `uv`, Arch blocks system `pip` (PEP 668), about 62 MB of packages | one static file |
| Dependencies | MCP SDK pulls Starlette, uvicorn, OpenTelemetry, unused on stdio | MCP SDK and the standard library |
| Cancel | blocking `urllib` call in a thread, keeps running | request context closes the HTTP connection |

Memory matters on this machine: RAM is shared with the iGPU, and the model weights (about 22 GB) already exceed the carve-out.

GUI clients started from the Hyprland launcher may not see the shell `PATH`. One binary at a fixed absolute path avoids "command not found" problems.

Cost: a third toolchain in the fork (C/C++, Python, Go). It builds outside CMake and does not touch upstream files.

### D3. Official Go SDK

Use `github.com/modelcontextprotocol/go-sdk` (package `mcp`), pinned to one release in `go.mod`. v1.7.0 supports protocol version 2026-07-28. It provides `mcp.NewServer`, typed tools with `mcp.AddTool` (schema generated from struct tags, input validated), `&mcp.StdioTransport{}`, progress through `ServerSession.NotifyProgress`, and context cancellation. Check the exact names against the pinned version when phase 1 starts. Do not use the unofficial `mark3labs/mcp-go`.

### D4. Stream from llama-server, even though the MCP result is one message

The bridge sends `stream: true` and `return_progress: true` to `/v1/chat/completions` and reads the SSE stream. It returns one complete tool result at the end. Streaming inside the bridge gives three things:

- Progress: `prompt_progress` (`processed/total`) during prompt processing, then a token count during generation, forwarded as MCP progress notifications when the client sent a progress token.
- An idle timeout (no chunk for N seconds) instead of one total read timeout. A long but healthy generation is not cut off.
- Cancellation that works: when the client cancels, the request context is cancelled, the connection closes, and `llama-server` stops the generation (it checks `is_connection_closed`, `tools/server/server-http.cpp`). This frees the slot for the next task.

### D5. Standard library HTTP client and SSE parser

`net/http` and a small SSE line reader. No third-party HTTP or SSE library. `llama-server` only sends `data: {...}` lines and `data: [DONE]`.

### D6. No tools that act

The bridge has no shell, file or network tools. The local model only returns text. The calling agent reviews it and decides what to do. `execute` (D10) runs only the bridge's own commands, never shell commands. This keeps the bridge safe to give to any agent.

### D7. Concurrency

Each bridge process has its own semaphore (`LLAMA_MCP_MAX_CONCURRENCY`, default 2). With four clients open, up to 8 requests can be sent at once. `llama-server` queues anything beyond its `-np 2` slots, so this is safe. A global limit across processes is not needed now. Phase 4 can show queue state from `GET /slots` in progress messages if waiting is confusing.

### D8. Reuse the prompt cache

Prompt processing is the slow part on the 890M, so the bridge keeps the start of every prompt the same, so `llama-server` can reuse the cached prefix:

- The default system prompt and the server instructions are constants. Nothing variable (time, request id, client name) goes into them.
- Messages keep a fixed order: the constant system prompt first, then the variable task, context and files. When an agent sends the same files again, it should send them in the same order, so the shared part stays a prefix.
- `cache_prompt` stays at its default (`true`). The bridge does not set `id_slot`. `llama-server` already sends a request to the slot whose cached prompt matches best (`--slot-prompt-similarity`, `common/arg.cpp`).
- Phase 3 measures it: the second of two calls with the same files should show a large `cache` count in `prompt_progress` and a lower prompt time in `timings`.

Other delegation servers report the same idea (one estimates 30 to 50 percent less prompt processing from a shared system prompt prefix). That number is their estimate, not a measurement here.

### D9. A self-check command

`llama-mcp-server --check` runs outside MCP and prints, for a human: the config in use, whether `llama-server` answers `/health`, the model from `/v1/models`, the slot count from `/props` or `/slots`, and one short test completion with its speed. It exits non-zero on any failure. An MCP server starts even when its backend is missing and only fails at the first tool call, which is hard to see from inside a client. Run `--check` after install and whenever a client shows errors.

### D10. Two tools only: `search` and `execute`

Every MCP client loads the full tool list (names, descriptions, JSON schemas) into the model context, for every session and for every open client. Four tools with the full schemas of `delegate_task` and `chat` cost tokens on every session, also when no task is delegated. So the bridge lists two small tools:

- `search` returns only the part of the command reference that matches a pattern of at least 3 letters. An empty or shorter query returns one fixed example plan and nothing else.
- `execute` takes a plan: a list of steps, each one a command from the registry with its arguments, run in order.

Token goals, checked by tests (section 8): `tools/list` under 1500 bytes, `search` with an empty query under 800 characters, `search` with a match under 1500 characters, and no `usage` or `timings` in the default `execute` result. These sizes are targets. The saving against four tools is an estimate until phase 2 measures it.

One registry in `internal/registry` holds each command: name, one-line summary, arguments, handler. `search` reads it, `execute` runs it, and argument validation uses it, so the help text cannot drift from the behavior. Adding a command later (for example `delegate_agent` in phase 5) adds one registry entry and no new MCP tool.

Costs: an agent needs the syntax once. The server instructions say one line ("call `search` with no query first"), and the delegation rules in `docs/examples/CLAUDE.delegation.md` include the example plan, so agents can skip `search` in practice. Clients that ask for permission per tool see one `execute` prompt per plan instead of one per command.

## 4. Repository layout

All new, under one directory. No existing file is changed apart from doc links.

```
tools/mcp-server-go/
    go.mod, go.sum             module, SDK pin, go directive
    README.md                  short; links to docs/mcp-server.md
    cmd/llama-mcp-server/
        main.go                flags, env, logging to stderr, run stdio
    internal/config/           Settings from env and flags, validation
    internal/llama/            HTTP client, SSE reader, health, models
    internal/prompt/           task prompt builder, default system prompt
    internal/registry/         command registry: name, summary, args, handler (used by search and execute)
    internal/tools/            the two MCP tools, search and execute
    internal/llama/fake/       fake llama-server for tests (httptest)
docs/mcp-server.md             user guide (phase 4)
docs/examples/CLAUDE.delegation.md  example delegation rules for agents (phase 4)
scripts/amd-890m/install-mcp.sh  build and install the binary (phase 4)
```

## 5. Tools

Two MCP tools. Everything else is a command inside `execute`.

| Tool | Input | Result |
| --- | --- | --- |
| `search` | `query` (optional string) | Matching command help as plain text, see below |
| `execute` | `plan` (list of steps `{command, args}`), `continue_on_error` (bool, default false), `verbose` (bool, default false) | Compact JSON array, one entry per step |

The `execute` input schema stays small on purpose: `args` is a free object, validated at run time against the registry, not described in `tools/list`.

### Commands

| Command | Arguments | Result (default) |
| --- | --- | --- |
| `delegate_task` | `task` (required), `context`, `files` (list of `{path, content}`), `system_prompt`, `max_tokens`, `temperature`, `thinking` | `content`, `reasoning_content` (if any), `finish_reason` |
| `chat` | `messages` (list of `{role, content}`, roles `system`, `user`, `assistant`), same options | same as above |
| `list_models` | none | model ids from `GET /v1/models` |
| `health` | none | `ok`, `http_status`; `ok: false` instead of an error when the server is down |

With `verbose: true` the result of `delegate_task` and `chat` also has `model`, `usage`, `timings` and `elapsed_s`.

### search

- The query is trimmed. Fewer than 3 characters (empty, missing, or 1 to 2 letters): return only a fixed help text of a few lines with the syntax and this example, and no registry content.

```
execute {"plan":[{"command":"health"},{"command":"delegate_task","args":{"task":"Write a unit test for parse()","files":[{"path":"a.go","content":"..."}],"thinking":false}}]}
```

- 3 or more characters: case-insensitive substring match over command names, argument names and summaries. Return only the matching commands, one line each, like `delegate_task(task: string, context?: string, files?: [{path, content}], ...) - summary`. At most `LLAMA_MCP_SEARCH_MAX_RESULTS` entries. If the query equals a command name, return that command with one line per argument.
- No match: one line, `no match for "<query>", call search with no query for an example`.
- Never returns full JSON schemas.

### execute

- The whole plan is checked before step 1 runs: unknown command, bad arguments, or more than `LLAMA_MCP_MAX_PLAN_STEPS` steps return an error result that names the step and says `search "<command>"`. Nothing runs.
- Steps run in order, one at a time, each through the same limits as a single call (concurrency semaphore, input size, idle and total timeout, token cap).
- The plan stops at the first failed step and marks the rest `skipped`, unless `continue_on_error` is true.
- Result entries look like `{"step":1,"command":"health","ok":true,"result":{...}}`, with no pretty printing. `LLAMA_MCP_MAX_OUTPUT_CHARS` applies to the whole result: the longest `content` is cut and a note is added.
- Progress notifications name the step (`step 2/3 delegate_task`) and carry the prompt and token progress of D4.
- Cancelling the call cancels the running step and skips the rest.
- Steps do not use results of earlier steps in v1. A plan is a batch: for example `health` then `delegate_task`, or several tasks in one round trip. Passing a result into a later step can be added if agents need it.

### Details to keep

- `delegate_task` builds one user message: `## Task`, `## Context`, then one `## File: <path>` fenced block per file, with a default system prompt for a careful engineer that uses only the given context, says what is missing instead of guessing, and returns complete code in fenced blocks.
- Server instructions (MCP `instructions`) are two or three lines: the local model has no tools, files or internet, every needed file must be in the call, check the answer, and call `search` with no query for the syntax.
- `thinking` sets `chat_template_kwargs.enable_thinking`. This fork merges per-request `chat_template_kwargs` (`tools/server/server-common.cpp`). Qwen3.x templates read it. `thinking: false` is much faster for short tasks on the 890M.
- Errors (input too large, server down, HTTP error, idle timeout) are `ok: false` entries in the `execute` result, and a whole-call error result with `isError: true` when the plan itself is invalid, so the agent can react.
- Annotations on both tools: not destructive, closed world.
- Progress notifications (D4) and `LLAMA_MCP_MAX_OUTPUT_CHARS` (cut `content` and add a note when it is longer, so a long answer does not hit a client limit; Claude Code: `MAX_MCP_OUTPUT_TOKENS`, default 25,000 tokens).
- Client prompts from the earlier four-tool design do not carry over: agents now call `execute`.

## 6. Configuration

Environment variables, so every client can set them in its config. Main ones also as flags.

| Variable | Default | Why this default |
| --- | --- | --- |
| `LLAMA_MCP_BASE_URL` | `http://127.0.0.1:8080` | `llama-server` on the same machine |
| `LLAMA_MCP_MODEL` | empty | only needed in router mode |
| `LLAMA_MCP_LLAMA_API_KEY` | empty | only if `llama-server --api-key` is used |
| `LLAMA_MCP_MAX_CONCURRENCY` | `2` | matches `-np 2` |
| `LLAMA_MCP_IDLE_TIMEOUT` | `120` s | no SSE chunk for this long means stuck |
| `LLAMA_MCP_TOTAL_TIMEOUT` | `900` s | hard stop per call |
| `LLAMA_MCP_MAX_INPUT_CHARS` | `200000` | about 50k tokens, fits one task in `-c 65536` with `--kv-unified` |
| `LLAMA_MCP_DEFAULT_MAX_TOKENS` | `2048` | short answers by default; prompt processing dominates on the iGPU |
| `LLAMA_MCP_MAX_TOKENS_CAP` | `16384` | upper limit an agent can ask for |
| `LLAMA_MCP_MAX_OUTPUT_CHARS` | `80000` | stays under the Claude Code output limit |
| `LLAMA_MCP_MAX_PLAN_STEPS` | `8` | a plan is a short batch, not a program |
| `LLAMA_MCP_SEARCH_MAX_RESULTS` | `5` | keeps `search` output small |
| `LLAMA_MCP_THINKING` | empty | default for `thinking` when the call does not set it; empty keeps the server default |
| `LLAMA_MCP_LOG_LEVEL` | `info` | logs go to stderr only; stdout belongs to MCP |

Client timeouts must be at least `LLAMA_MCP_TOTAL_TIMEOUT`, see section 8.

## 7. What this PC needs

### llama-server must be running before the agents call it

The bridge does not start `llama-server`. Loading 22 GB of weights takes too long for a tool call, and four clients would start four servers. Run it as a systemd user service instead:

- `~/.config/systemd/user/llama-server.service` runs `scripts/amd-890m/run-server.sh` with `MODEL=...` and the delegation flags `-c 65536 -np 2 --kv-unified`.
- `systemctl --user enable --now llama-server`, plus `loginctl enable-linger $USER` if it must run without a login session.
- The `health` command lets an agent check that it is up.

The GPU power level and zram settings from the 890M plan apply here too.

### Install on Omarchy

```bash
sudo pacman -S --needed go
cd tools/mcp-server-go
CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o ~/.local/bin/llama-mcp-server ./cmd/llama-mcp-server
```

`scripts/amd-890m/install-mcp.sh` wraps this. Client configs use the absolute path `/home/<user>/.local/bin/llama-mcp-server`, because apps started from the Hyprland launcher may not have `~/.local/bin` on `PATH`.

Arch's `go` package follows the latest Go release. `go.mod` sets the minimum `go` version, which is enough for one binary.

### Tell the agents when to delegate

Agents do not use a tool well unless they are told when to. Phase 4 adds `docs/examples/CLAUDE.delegation.md`, a short block to copy into a project's or the global `CLAUDE.md` (Claude Code), and the same text for the other clients' rule files (`AGENTS.md`, Cursor rules, Antigravity rules). Content:

- Delegate through `llama-local` `execute` with the `delegate_task` command (include the example plan from `search`): boilerplate, tests from a clear spec, docstrings and comments, small refactors with the full file attached, summaries of logs or long files.
- Do not delegate: design decisions, security-relevant code, anything that needs files the agent did not attach, or work where a wrong answer is expensive.
- Always attach every needed file in `files`. Set `thinking: false` for short mechanical tasks.
- Review the result before using it. Never run delegated code without reading it.

### Client configs (phase 4 puts these in docs/mcp-server.md)

| Client | Where | Timeout to raise |
| --- | --- | --- |
| Claude Code | `claude mcp add --transport stdio llama-local -- /home/<user>/.local/bin/llama-mcp-server` | `MCP_TOOL_TIMEOUT` (ms) or `"timeout"` in `.mcp.json` |
| Grok Build | `grok mcp add llama-local -- <path>` or `[mcp_servers.llama-local]` in `~/.grok/config.toml`; also reads `.mcp.json` and `~/.claude.json` | `tool_timeout_sec` (default 6000 s, already enough) |
| Cursor | `~/.cursor/mcp.json`, `"type": "stdio"` | none found in the docs |
| Antigravity | `~/.gemini/config/mcp_config.json` or `.agents/mcp_config.json` | `timeoutSeconds` (default 180 s per tool call, too short) |
| Another machine | any of the above with `ssh -T -o BatchMode=yes geekom /home/<user>/.local/bin/llama-mcp-server` as the command | same as the client; needs SSH key login |

Grok Build may pick up the Claude Code entry on its own. Check `grok mcp doctor` before adding it twice.

## 8. Tests

Unit tests (`go test ./...`, no model, no GPU):

Registry, `search` and `execute` (against the fake `llama-server`):

- `search`: empty, whitespace-only, 1-letter and 2-letter queries return only the help text. A 3-letter query (`del`) returns only matching commands. Matching ignores case. No match returns the one-line message. Results stop at `LLAMA_MCP_SEARCH_MAX_RESULTS`. A command name returns one line per argument.
- `execute`: steps run in order (the fake server sees the requests in that order). The first failed step stops the plan and marks the rest `skipped`. With `continue_on_error` all steps run. An unknown command, bad arguments or too many steps reject the whole plan and the fake server sees zero requests. The default result has no `usage` or `timings`, `verbose` adds them. The output cap cuts the longest `content`.
- Token budget: `tools/list` is exactly two tools and under 1500 bytes of JSON. `search` with an empty query is under 800 characters. `search` with one matching command is under 1500 characters.

Handler and client tests, for each command:

- Prompt builder output for task, context and files.
- Config: env parsing, flag override, invalid values.
- SSE reader: content and reasoning deltas, `prompt_progress`, final chunk with `usage` and `timings`, `[DONE]`, malformed lines.
- Handlers against a fake `llama-server` (`httptest.Server`): request body (`max_tokens` capped, `chat_template_kwargs` only when set, `model` only when set, auth header), input size limit, output cut, HTTP error and unreachable server as `isError` results.
- Concurrency: with limit 1, a second call waits.
- Cancellation: cancel the tool context during generation and check that the fake server sees the connection close.
- Idle timeout: the fake server stops sending, the call fails with a clear message.

Protocol test: start the built binary as a subprocess and run `initialize`, `tools/list` and `tools/call` over stdio with the SDK's client (`mcp.CommandTransport`), with and without a progress token.

Prompt cache: against the fake server, two calls with the same files send byte-identical system prompts and message prefixes.

`--check`: passes against the fake server, fails with a clear message when the server is down.

Static checks: `go vet`, `gofmt -l`, and `staticcheck` if available.

## 9. Phases and acceptance criteria

| Phase | Work | Done when |
| --- | --- | --- |
| 1. Skeleton | `go.mod` with pinned SDK, `main.go`, config, command registry, `search`, `execute`, commands `health` and `list_models` | Binary builds with `CGO_ENABLED=0`. Protocol test lists exactly the two tools and `tools/list` is under 1500 bytes. `health` inside `execute` reports a down server as `ok: false`. |
| 2. Delegation | streaming client, SSE reader, commands `delegate_task` and `chat`, plan limits, error results | All unit tests in section 8 pass, including cancellation and idle timeout. |
| 3. On the Geekom | install script, systemd user unit for `llama-server`, real model, `--check` | `--check` passes. `delegate_task` returns an answer from Qwen3.6 in Claude Code. Cancelling a call frees the `llama-server` slot within a few seconds (check `GET /slots` or the server log). A repeated call with the same files reuses the cached prefix (D8). Start time and RSS per bridge process are measured and written into this plan. `-np 2` and `-np 4` are compared with two and four parallel calls; keep 2 unless 4 gives more total tokens per second without making single calls much slower. |
| 4. All clients and docs | `docs/mcp-server.md`, configs for the four clients and SSH, `docs/examples/CLAUDE.delegation.md` | Each client lists the two tools and completes one `execute` plan with a `delegate_task` step. Antigravity runs a call longer than 180 s with the raised timeout. Progress shows up in at least one client. Claude Code subagents (Task tool) are tested: either they can call `delegate_task`, or the docs say they cannot and only the main session delegates. |
| 5. Optional: sandboxed agent mode | a separate tool, for example `delegate_agent`, that lets the local model read files, edit them and run tests in a working directory, confined with bubblewrap (`pacman -S bubblewrap`) | Only after phases 1 to 4 are used for a while. Needs its own plan and security review. Off by default. The result is a diff for the calling agent to review, never applied changes. |

## 10. Definition of done for this PC

- One `llama-server` runs as a user service with the 890M flags and two slots.
- `llama-mcp-server` is one static binary at an absolute path, installed with one script.
- Claude Code, Grok Build, Cursor and Antigravity each delegate a task and get the answer, at the same time if needed.
- A cancelled task stops generating at once and does not block the next one.
- No new network listener: `ss -ltnp` shows only `llama-server` on `127.0.0.1:8080`.
- Four open clients add less than about 60 MB of RAM in total for their bridges.

## 11. Related projects

No existing project was found that does all of this in Go with the official SDK. Several do parts of it, mostly in Node or Python. Ideas taken from them are marked above (D8, D9, delegation rules, phase 5).

| Project | Language | What it does | Taken from it |
| --- | --- | --- | --- |
| `chrishorne74/mcp-local-llama` | Node | Task-specific tools (summarize, classify, ...) for a local llama.cpp server | Delegation rules in `CLAUDE.md` |
| `fegone/claude-code-delegate-local` | Python | Agent loop with file and shell tools, batches, many backends | Shared system prompt for cache reuse, heartbeat progress, claim that Claude Code subagents do not get MCP servers |
| `ComputerSaysNull/claude-delegate-local-mcp` | Python | One-shot and agentic delegation, shell confined with bubblewrap | `--doctor` style self-check, per-turn progress to avoid timeouts, bubblewrap for phase 5 |
| `shreyashp77/Llama-Bridge` | Python | Cloud model plans, local llama.cpp model writes code | Confirms the planner and worker split |
| `kbrisso/byte-vision-mcp` | Go | Text completion with local llama.cpp models over MCP | Shows Go works for this; details not checked |

Claude Code subagents and MCP: one project says subagents started with Claude Code's Task tool do not get MCP servers. This is checked in phase 4, not assumed.

## 12. Not verified yet

- Exact Go SDK names in the pinned release (`AddTool`, `NotifyProgress`, `GetProgressToken`, `CommandTransport`).
- Whether Cursor and Antigravity send progress tokens and show progress.
- Whether `llama-server` stops a request quickly on disconnect during prompt processing, not only during generation.
- The client config formats in the live clients (read from their docs on 2026-12-11).
- Start time and memory of the Go binary (expected numbers in D2 are estimates).
- The prompt cache gain from D8 on this machine.
- Whether Claude Code subagents can call MCP tools.
- The token saving of two tools against four is an estimate. Phase 2 measures the `tools/list` size, and phase 3 compares the context use of a real session.
- Whether agents write a valid plan from the example alone, or call `search` first every time.
- Whether clients that ask permission per tool show a readable prompt for an `execute` plan.

Sources for client configs: [Claude Code MCP](https://code.claude.com/docs/en/mcp), [Grok Build MCP servers](https://docs.x.ai/build/features/mcp-servers), [Cursor MCP](https://cursor.com/docs/context/mcp), [Antigravity MCP](https://antigravity.google/docs/mcp), [Go MCP SDK](https://github.com/modelcontextprotocol/go-sdk).
