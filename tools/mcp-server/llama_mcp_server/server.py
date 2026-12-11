"""MCP server definition: tools that forward work to a local llama-server."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .backend import BackendError, LlamaBackend
from .config import Settings

INSTRUCTIONS = """\
This server runs a local open-weight model (llama.cpp llama-server) on the user's own machine.
Use delegate_task to hand off self-contained implementation or coding work: write a function,
draft a test, refactor a snippet, explain code, summarize text. The local model has no tools,
no internet and no file system access. Put every file or detail it needs into the call.
It is slower and less capable than a frontier model, so check its answer before you use it.
"""

DEFAULT_SYSTEM_PROMPT = (
    "You are a careful senior software engineer working on a delegated task. "
    "Follow the instructions exactly. Use only the context that is given. "
    "If something needed is missing, say what is missing instead of guessing. "
    "Return complete code in fenced blocks with the file path in a comment, then a short note on assumptions."
)

_LOCAL = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


class FileInput(BaseModel):
    path: Annotated[str, Field(description="File path, for reference only. The server does not read or write files.")]
    content: Annotated[str, Field(description="Full or partial file content")]


class ChatMessage(BaseModel):
    role: Annotated[Literal["system", "user", "assistant"], Field(description="Message role")]
    content: Annotated[str, Field(description="Message text")]


MaxTokens = Annotated[int | None, Field(default=None, ge=1, description="Max tokens to generate. Capped by the server.")]
Temperature = Annotated[float | None, Field(default=None, ge=0.0, le=2.0, description="Sampling temperature. Default: llama-server's setting.")]
Thinking = Annotated[
    bool | None,
    Field(
        default=None,
        description="Turn the model's thinking mode on or off (sent as chat_template_kwargs.enable_thinking; works for templates that read it, such as Qwen3.x). Default: server setting.",
    ),
]


def build_task_messages(
    task: str,
    context: str | None,
    files: list[FileInput] | None,
    system_prompt: str | None,
) -> list[dict[str, Any]]:
    parts = [f"## Task\n\n{task.strip()}"]
    if context:
        parts.append(f"## Context\n\n{context.strip()}")
    for f in files or []:
        parts.append(f"## File: {f.path}\n\n```\n{f.content}\n```")
    return [
        {"role": "system", "content": system_prompt or DEFAULT_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _check_size(settings: Settings, messages: list[dict[str, Any]]) -> None:
    total = sum(len(m["content"]) for m in messages)
    if total > settings.max_input_chars:
        raise ToolError(
            f"input is {total} characters, the limit is {settings.max_input_chars} (LLAMA_MCP_MAX_INPUT_CHARS). "
            "Send less context or split the task."
        )


def create_server(settings: Settings, backend: LlamaBackend | None = None) -> MCPServer:
    backend = backend or LlamaBackend(settings)
    mcp = MCPServer(name="llama-local", instructions=INSTRUCTIONS, version="0.1.0")

    async def _chat(messages, max_tokens, temperature, thinking) -> dict[str, Any]:
        _check_size(settings, messages)
        try:
            return await backend.chat(messages, max_tokens=max_tokens, temperature=temperature, thinking=thinking)
        except BackendError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(
        title="Delegate a task to the local model",
        description=(
            "Send a self-contained coding or implementation task to the local llama.cpp model and get its answer back. "
            "The local model cannot see files or the internet: include all needed code in `files` or `context`. "
            "Returns the answer text plus token usage and timing."
        ),
        annotations=_LOCAL,
    )
    async def delegate_task(
        task: Annotated[str, Field(min_length=1, description="What to do, written as clear instructions")],
        context: Annotated[str | None, Field(default=None, description="Background, constraints, conventions, error logs")] = None,
        files: Annotated[list[FileInput] | None, Field(default=None, description="Files the task needs, with their content")] = None,
        system_prompt: Annotated[str | None, Field(default=None, description="Replace the default engineer system prompt")] = None,
        max_tokens: MaxTokens = None,
        temperature: Temperature = None,
        thinking: Thinking = None,
    ) -> dict[str, Any]:
        messages = build_task_messages(task, context, files, system_prompt)
        return await _chat(messages, max_tokens, temperature, thinking)

    @mcp.tool(
        title="Chat with the local model",
        description="Pass a raw list of chat messages to the local llama.cpp model (OpenAI chat format, text only) and return its reply.",
        annotations=_LOCAL,
    )
    async def chat(
        messages: Annotated[list[ChatMessage], Field(min_length=1, description="Conversation, oldest first")],
        max_tokens: MaxTokens = None,
        temperature: Temperature = None,
        thinking: Thinking = None,
    ) -> dict[str, Any]:
        msgs = [m.model_dump() for m in messages]
        return await _chat(msgs, max_tokens, temperature, thinking)

    @mcp.tool(
        title="List local models",
        description="List the models the local llama-server serves (proxy of GET /v1/models).",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False),
    )
    async def list_models() -> dict[str, Any]:
        try:
            status, payload = await backend.request("GET", "/v1/models")
        except BackendError as exc:
            raise ToolError(str(exc)) from exc
        if status != 200:
            raise ToolError(f"llama-server returned HTTP {status}")
        return payload if isinstance(payload, dict) else {"data": payload}

    @mcp.tool(
        title="Local model health",
        description="Check whether the local llama-server is up and has a model loaded (proxy of GET /health).",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False),
    )
    async def health() -> dict[str, Any]:
        try:
            status, payload = await backend.request("GET", "/health")
        except BackendError as exc:
            return {"ok": False, "http_status": None, "error": str(exc)}
        return {"ok": status == 200, "http_status": status, "body": payload}

    return mcp
