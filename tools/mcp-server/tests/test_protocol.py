"""Real MCP protocol tests: a subprocess over stdio and over Streamable HTTP, both against the fake llama-server."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = "2025-06-18"


def spawn(args, env_extra):
    env = {**os.environ, "PYTHONPATH": str(ROOT), **env_extra}
    return subprocess.Popen(
        [sys.executable, "-m", "llama_mcp_server", *args],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True,
    )


class Stdio:
    def __init__(self, proc):
        self.proc = proc
        self.next_id = 1

    def send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None):
        rid = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        while True:
            line = self.proc.stdout.readline()
            assert line, "server closed stdout: " + self.proc.stderr.read()
            msg = json.loads(line)
            if msg.get("id") == rid:
                return msg


def test_stdio_handshake_list_and_call(fake):
    proc = spawn(["--transport", "stdio"], {"LLAMA_MCP_BASE_URL": fake.url})
    try:
        c = Stdio(proc)
        init = c.request("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        })
        assert init["result"]["serverInfo"]["name"] == "llama-local"
        assert "tools" in init["result"]["capabilities"]
        assert "delegate_task" in init["result"]["instructions"]
        c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools = {t["name"]: t for t in c.request("tools/list")["result"]["tools"]}
        assert set(tools) == {"delegate_task", "chat", "list_models", "health"}
        assert tools["delegate_task"]["inputSchema"]["required"] == ["task"]

        res = c.request("tools/call", {"name": "delegate_task", "arguments": {"task": "say hi"}})["result"]
        assert res.get("isError") is not True
        assert res["structuredContent"]["content"].startswith("echo:")
        assert json.loads(res["content"][0]["text"])["usage"]["total_tokens"] == 13

        # a failing call comes back as an isError tool result, not a protocol error
        err = c.request("tools/call", {"name": "delegate_task", "arguments": {"task": ""}})["result"]
        assert err["isError"] is True
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=10)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def post(url, body, token=None, host=None, raw_auth=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json, text/event-stream")
    req.add_header("MCP-Protocol-Version", PROTOCOL)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if raw_auth is not None:
        req.add_header("Authorization", raw_auth)
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


TOKEN = "test-token-0123456789abcdefghij"


@pytest.fixture
def http_server(fake):
    port = free_port()
    proc = spawn(["--transport", "http", "--port", str(port)], {
        "LLAMA_MCP_BASE_URL": fake.url,
        "LLAMA_MCP_TOKEN": TOKEN,
        "LLAMA_MCP_ALLOWED_HOSTS": "mcp.example.test",
    })
    url = f"http://127.0.0.1:{port}/mcp"
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.terminate()
        pytest.fail("http server did not start: " + proc.stderr.read())
    yield url
    proc.terminate()
    proc.wait(timeout=10)


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}}}


def test_http_requires_token(http_server):
    assert post(http_server, INIT)[0] == 401
    assert post(http_server, INIT, token="wrong-token-wrong-token-wrong")[0] == 401
    assert post(http_server, INIT, raw_auth="Basic " + TOKEN)[0] == 401
    # a bare token (no Bearer prefix) is accepted too
    assert post(http_server, INIT, raw_auth=TOKEN)[0] == 200


def test_http_handshake_and_call(http_server):
    status, init = post(http_server, INIT, token=TOKEN)
    assert status == 200, init
    assert init["result"]["serverInfo"]["name"] == "llama-local"

    status, tools = post(http_server, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=TOKEN)
    assert status == 200, tools
    assert {t["name"] for t in tools["result"]["tools"]} == {"delegate_task", "chat", "list_models", "health"}

    status, res = post(http_server, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                     "params": {"name": "chat", "arguments": {"messages": [{"role": "user", "content": "ping"}]}}},
                       token=TOKEN)
    assert status == 200, res
    assert res["result"]["structuredContent"]["content"] == "echo: ping"


def test_http_host_check(http_server):
    # tunnel hostname from LLAMA_MCP_ALLOWED_HOSTS is accepted, unknown hosts are not
    assert post(http_server, INIT, token=TOKEN, host="mcp.example.test")[0] == 200
    assert post(http_server, INIT, token=TOKEN, host="evil.example.test")[0] != 200


def test_http_refuses_to_start_without_token(fake):
    proc = spawn(["--transport", "http", "--port", str(free_port())], {"LLAMA_MCP_BASE_URL": fake.url, "LLAMA_MCP_TOKEN": ""})
    out, err = proc.communicate(timeout=20)
    assert proc.returncode != 0
    assert "LLAMA_MCP_TOKEN" in err
