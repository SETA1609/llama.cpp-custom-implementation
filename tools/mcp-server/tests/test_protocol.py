"""Real MCP protocol test: a subprocess over stdio against the fake llama-server."""

import json
import os
import subprocess
import sys
from pathlib import Path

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
    proc = spawn([], {"LLAMA_MCP_BASE_URL": fake.url})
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
