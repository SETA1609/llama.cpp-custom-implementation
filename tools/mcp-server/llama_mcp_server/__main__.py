"""Command line entry point: `python -m llama_mcp_server` or `llama-mcp-server`."""

from __future__ import annotations

import argparse
import logging
import sys

from .config import Settings
from .server import create_server


def main(argv: list[str] | None = None) -> None:
    settings = Settings.from_env()
    p = argparse.ArgumentParser(
        prog="llama-mcp-server",
        description="MCP bridge to a local llama-server, over stdio. Start it from an MCP client, not by hand.",
    )
    p.add_argument("--base-url", default=settings.base_url, help="llama-server URL (env LLAMA_MCP_BASE_URL)")
    p.add_argument("--model", default=settings.model, help="model name sent to llama-server (env LLAMA_MCP_MODEL)")
    p.add_argument("--max-concurrency", type=int, default=settings.max_concurrency, help="env LLAMA_MCP_MAX_CONCURRENCY")
    p.add_argument("--timeout", type=float, default=settings.timeout_s, help="seconds, env LLAMA_MCP_TIMEOUT")
    args = p.parse_args(argv)

    settings.base_url = args.base_url.rstrip("/")
    settings.model = args.model
    settings.max_concurrency = args.max_concurrency
    settings.timeout_s = args.timeout

    # stdout belongs to the MCP protocol, so log to stderr
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    create_server(settings).run("stdio")


if __name__ == "__main__":
    main()
