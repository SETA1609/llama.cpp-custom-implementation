"""Small client for the llama-server HTTP API (OpenAI-compatible endpoints).

Uses only the standard library, so the bridge needs no HTTP client beyond what the MCP SDK brings.
Blocking calls run in a worker thread, and a semaphore limits how many run at the same time.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

import anyio

from .config import Settings


class BackendError(Exception):
    """llama-server could not be reached or returned an error."""


class LlamaBackend:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._limiter: anyio.CapacityLimiter | None = None

    @property
    def limiter(self) -> anyio.CapacityLimiter:
        # created lazily, so it binds to the running event loop
        if self._limiter is None:
            self._limiter = anyio.CapacityLimiter(max(1, self.settings.max_concurrency))
        return self._limiter

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        url = self.settings.base_url + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.settings.llama_api_key:
            req.add_header("Authorization", f"Bearer {self.settings.llama_api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.settings.timeout_s) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BackendError(f"llama-server at {self.settings.base_url} not reachable: {exc}") from exc
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = raw.decode(errors="replace")
        return status, payload

    async def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        async with self.limiter:
            return await anyio.to_thread.run_sync(self._request, method, path, body)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        temperature: float | None = None,
        thinking: bool | None = None,
    ) -> dict[str, Any]:
        s = self.settings
        n = s.default_max_tokens if max_tokens is None else max_tokens
        body: dict[str, Any] = {
            "messages": messages,
            "max_tokens": max(1, min(n, s.max_tokens_cap)),
            "stream": False,
        }
        if s.model:
            body["model"] = s.model
        if temperature is not None:
            body["temperature"] = temperature
        if thinking is not None:
            # llama-server merges per-request chat_template_kwargs; Qwen3.x templates read enable_thinking
            body["chat_template_kwargs"] = {"enable_thinking": thinking}

        started = time.monotonic()
        status, payload = await self.request("POST", "/v1/chat/completions", body)
        elapsed = time.monotonic() - started
        if status != 200 or not isinstance(payload, dict):
            raise BackendError(f"llama-server returned HTTP {status}: {_short(payload)}")

        choices = payload.get("choices") or []
        if not choices:
            raise BackendError(f"llama-server returned no choices: {_short(payload)}")
        message = choices[0].get("message") or {}
        result: dict[str, Any] = {
            "content": message.get("content") or "",
            "finish_reason": choices[0].get("finish_reason"),
            "model": payload.get("model"),
            "usage": payload.get("usage"),
            "timings": payload.get("timings"),
            "elapsed_s": round(elapsed, 3),
        }
        if message.get("reasoning_content"):
            result["reasoning_content"] = message["reasoning_content"]
        return result


def _short(payload: Any, limit: int = 500) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return text if len(text) <= limit else text[:limit] + "..."
