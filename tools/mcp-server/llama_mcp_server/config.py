"""Settings, read from environment variables and overridden by CLI flags."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value else default


@dataclass
class Settings:
    # llama-server connection
    base_url: str = "http://127.0.0.1:8080"
    model: str = ""
    llama_api_key: str = ""  # sent as Bearer to llama-server if it runs with --api-key

    # limits
    max_concurrency: int = 2
    timeout_s: float = 600.0
    max_input_chars: int = 200_000
    default_max_tokens: int = 2048
    max_tokens_cap: int = 16384

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            base_url=os.environ.get("LLAMA_MCP_BASE_URL", cls.base_url).rstrip("/"),
            model=os.environ.get("LLAMA_MCP_MODEL", cls.model),
            llama_api_key=os.environ.get("LLAMA_MCP_LLAMA_API_KEY", cls.llama_api_key),
            max_concurrency=_env_int("LLAMA_MCP_MAX_CONCURRENCY", cls.max_concurrency),
            timeout_s=_env_float("LLAMA_MCP_TIMEOUT", cls.timeout_s),
            max_input_chars=_env_int("LLAMA_MCP_MAX_INPUT_CHARS", cls.max_input_chars),
            default_max_tokens=_env_int("LLAMA_MCP_DEFAULT_MAX_TOKENS", cls.default_max_tokens),
            max_tokens_cap=_env_int("LLAMA_MCP_MAX_TOKENS_CAP", cls.max_tokens_cap),
        )
