"""Command line entry point: `python -m llama_mcp_server` or `llama-mcp-server`."""

from __future__ import annotations

import argparse
import hmac
import logging
import sys

from .config import Settings
from .server import create_server

log = logging.getLogger("llama_mcp_server")


class BearerAuth:
    """ASGI middleware: every request must carry the token in the Authorization header.

    Accepts `Bearer <token>` and the bare `<token>`, because API-side MCP connectors differ in
    whether they add the `Bearer` prefix to the configured token.
    """

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            got = dict(scope.get("headers") or []).get(b"authorization", b"").strip()
            if got[:7].lower() == b"bearer ":
                got = got[7:].strip()
            if not hmac.compare_digest(got, self.token):
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")],
                })
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)


def build_http_app(settings: Settings):
    from mcp.server.transport_security import TransportSecuritySettings

    if not settings.token:
        raise SystemExit("LLAMA_MCP_TOKEN must be set for the HTTP transport (use a long random value)")
    if len(settings.token) < 24:
        raise SystemExit("LLAMA_MCP_TOKEN is too short, use at least 24 characters")

    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", *settings.allowed_hosts]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", *[f"https://{h}" for h in settings.allowed_hosts]],
    )
    app = create_server(settings).streamable_http_app(
        streamable_http_path=settings.path,
        stateless_http=True,
        json_response=True,
        transport_security=security,
        host=settings.host,
    )
    return BearerAuth(app, settings.token)


def main(argv: list[str] | None = None) -> None:
    settings = Settings.from_env()
    p = argparse.ArgumentParser(prog="llama-mcp-server", description="MCP bridge to a local llama-server")
    p.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    p.add_argument("--base-url", default=settings.base_url, help="llama-server URL (env LLAMA_MCP_BASE_URL)")
    p.add_argument("--model", default=settings.model, help="model name sent to llama-server (env LLAMA_MCP_MODEL)")
    p.add_argument("--host", default=settings.host, help="HTTP bind address (env LLAMA_MCP_HOST)")
    p.add_argument("--port", type=int, default=settings.port, help="HTTP port (env LLAMA_MCP_PORT)")
    p.add_argument("--max-concurrency", type=int, default=settings.max_concurrency, help="env LLAMA_MCP_MAX_CONCURRENCY")
    p.add_argument("--timeout", type=float, default=settings.timeout_s, help="seconds, env LLAMA_MCP_TIMEOUT")
    args = p.parse_args(argv)

    settings.base_url = args.base_url.rstrip("/")
    settings.model = args.model
    settings.host = args.host
    settings.port = args.port
    settings.max_concurrency = args.max_concurrency
    settings.timeout_s = args.timeout

    # stdout belongs to the MCP protocol on stdio, so log to stderr
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    if args.transport == "stdio":
        create_server(settings).run("stdio")
        return

    import uvicorn

    if settings.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("binding to %s: the MCP endpoint is reachable from the network, keep the token secret", settings.host)
    app = build_http_app(settings)
    log.info("MCP endpoint: http://%s:%d%s -> llama-server %s", settings.host, settings.port, settings.path, settings.base_url)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
