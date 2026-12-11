"""Tool behavior, called in-process through the MCP server object."""

import json

import anyio
import pytest

from fake_llama import FakeLlama
from llama_mcp_server.config import Settings
from llama_mcp_server.server import create_server
from mcp.server.mcpserver.exceptions import ToolError


def call(server, name, args):
    async def run():
        return await server.call_tool(name, args)
    return anyio.run(run)


def call_error(server, name, args) -> str:
    # in-process calls raise ToolError; the protocol layer turns it into an isError result (see test_protocol.py)
    with pytest.raises(ToolError) as exc:
        call(server, name, args)
    return str(exc.value)


def structured(result):
    # call_tool returns a CallToolResult; the tools return dicts, so structured content is set
    assert not result.is_error, result.content
    return result.structured_content


def test_delegate_task_builds_prompt_and_returns_answer(fake):
    s = Settings(base_url=fake.url, model="m1", llama_api_key="k", max_tokens_cap=100)
    out = structured(call(create_server(s), "delegate_task", {
        "task": "Write add(a, b)",
        "context": "Python 3.12",
        "files": [{"path": "src/math.py", "content": "def sub(a, b): return a - b"}],
        "max_tokens": 5000,
        "temperature": 0.2,
        "thinking": False,
    }))
    assert out["content"].startswith("echo:")
    assert out["reasoning_content"] == "thought"
    assert out["usage"]["total_tokens"] == 13
    assert "elapsed_s" in out

    req = fake.requests[-1]
    body = req["body"]
    assert req["path"] == "/v1/chat/completions"
    assert req["auth"] == "Bearer k"
    assert body["model"] == "m1"
    assert body["max_tokens"] == 100  # capped
    assert body["temperature"] == 0.2
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][0]["role"] == "system"
    user = body["messages"][1]["content"]
    assert "## Task" in user and "## File: src/math.py" in user and "Python 3.12" in user


def test_chat_passthrough_omits_unset_fields(fake):
    s = Settings(base_url=fake.url)
    out = structured(call(create_server(s), "chat", {"messages": [{"role": "user", "content": "hi"}]}))
    assert out["content"] == "echo: hi"
    body = fake.requests[-1]["body"]
    assert "model" not in body and "temperature" not in body and "chat_template_kwargs" not in body
    assert body["max_tokens"] == s.default_max_tokens


def test_input_size_cap(fake):
    s = Settings(base_url=fake.url, max_input_chars=50)
    assert "LLAMA_MCP_MAX_INPUT_CHARS" in call_error(create_server(s), "delegate_task", {"task": "x" * 100})
    assert fake.requests == []


def test_backend_error_is_tool_error():
    with FakeLlama(fail_chat=True) as f:
        err = call_error(create_server(Settings(base_url=f.url)), "chat", {"messages": [{"role": "user", "content": "hi"}]})
    assert "HTTP 500" in err


def test_unreachable_backend():
    s = Settings(base_url="http://127.0.0.1:9", timeout_s=2)
    assert "not reachable" in call_error(create_server(s), "delegate_task", {"task": "t"})
    out = structured(call(create_server(s), "health", {}))
    assert out["ok"] is False


def test_health_and_models(fake):
    server = create_server(Settings(base_url=fake.url))
    assert structured(call(server, "health", {}))["ok"] is True
    assert structured(call(server, "list_models", {}))["data"][0]["id"] == "fake-qwen"


def test_concurrency_limit():
    with FakeLlama(delay_s=0.3) as f:
        server = create_server(Settings(base_url=f.url, max_concurrency=1))

        async def run():
            async with anyio.create_task_group() as tg:
                for i in range(3):
                    tg.start_soon(server.call_tool, "chat", {"messages": [{"role": "user", "content": str(i)}]})
        anyio.run(run)
        assert len(f.requests) == 3
        assert f.max_in_flight == 1


@pytest.mark.parametrize("bad", [{"task": ""}, {}, {"task": "t", "temperature": 5}])
def test_schema_validation(fake, bad):
    call_error(create_server(Settings(base_url=fake.url)), "delegate_task", bad)
    assert fake.requests == []
