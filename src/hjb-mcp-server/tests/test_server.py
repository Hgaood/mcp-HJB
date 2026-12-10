"""Tests: reply parsing, HTTP calls to agents, auth, and a real MCP round trip."""

import asyncio
import json
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from hjb_mcp_server.agents import AgentConfig, ask_agent, extract_reply, load_agents
from hjb_mcp_server.server import build_app

TOKEN = "test-token"


# ---------- unit tests ----------

@pytest.mark.parametrize(
    "data,field,expected",
    [
        ({"reply": "hi"}, None, "hi"),
        ({"response": "yo"}, None, "yo"),
        ({"choices": [{"message": {"content": "oa"}}]}, None, "oa"),
        ({"message": {"content": "nested"}}, None, "nested"),
        ({"data": {"out": "deep"}}, "data.out", "deep"),
        ("plain text", None, "plain text"),
    ],
)
def test_extract_reply(data, field, expected):
    assert extract_reply(data, field) == expected


def test_load_agents_from_env():
    env = {
        "INSTINCT_URL": "https://i.example/chat",
        "INSTINCT_API_KEY": "k",
        "MUSE_MESSAGE_FIELD": "prompt",
        "MUSE_EXTRA_BODY": '{"mode": "social"}',
    }
    agents = load_agents(env)
    assert set(agents) == {"instinct", "muse"}
    assert agents["instinct"].configured and not agents["muse"].configured
    assert agents["muse"].message_field == "prompt"
    assert agents["muse"].extra_body == {"mode": "social"}


def test_ask_agent_sends_expected_request():
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"reply": "done", "conversation_id": "c1"})

    agent = AgentConfig(
        name="instinct", url="https://i.example/chat", description="x",
        api_key="secret", extra_body={"model": "fast"},
    )

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
            return await ask_agent(agent, "build a page", context="ctx", client=client)

    result = asyncio.run(run())
    assert result == {"agent": "instinct", "reply": "done", "conversation_id": "c1"}
    assert seen["auth"] == "Bearer secret"
    assert seen["body"] == {"model": "fast", "message": "build a page", "context": "ctx"}


def test_unconfigured_agent_errors():
    with pytest.raises(RuntimeError, match="MUSE_URL"):
        asyncio.run(ask_agent(AgentConfig(name="muse", url=None, description=""), "hi"))


def test_http_error_surfaces():
    agent = AgentConfig(name="muse", url="https://m.example", description="")

    async def run():
        transport = httpx2.MockTransport(lambda r: httpx2.Response(500, text="boom"))
        async with httpx2.AsyncClient(transport=transport) as client:
            await ask_agent(agent, "hi", client=client)

    with pytest.raises(RuntimeError, match="HTTP 500"):
        asyncio.run(run())


# ---------- end-to-end over real HTTP ----------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("server did not start")


@pytest.fixture(scope="module")
def servers():
    async def instinct(request):
        body = await request.json()
        return JSONResponse({"reply": f"Instinct heard: {body['message']}", "conversation_id": "i-1"})

    async def muse(request):
        body = await request.json()
        return JSONResponse({"choices": [{"message": {"content": f"Muse caption for: {body['prompt']}"}}]})

    fake_port, mcp_port = _free_port(), _free_port()
    fake = _serve(Starlette(routes=[Route("/instinct", instinct, methods=["POST"]),
                                    Route("/muse", muse, methods=["POST"])]), fake_port)
    env = {
        "INSTINCT_URL": f"http://127.0.0.1:{fake_port}/instinct",
        "MUSE_URL": f"http://127.0.0.1:{fake_port}/muse",
        "MUSE_MESSAGE_FIELD": "prompt",
    }
    mcp_server = _serve(build_app(agents=load_agents(env), token=TOKEN), mcp_port)
    yield f"http://127.0.0.1:{mcp_port}"
    fake.should_exit = mcp_server.should_exit = True


def test_rejects_missing_token(servers):
    r = httpx2.post(f"{servers}/mcp", json={})
    assert r.status_code == 401
    assert httpx2.get(f"{servers}/health").status_code == 200


def test_mcp_round_trip(servers):
    async def run():
        async with streamable_http_client(f"{servers}/mcp?key={TOKEN}") as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                a = await session.call_tool("ask_instinct", {"message": "hello"})
                b = await session.call_tool("ask_muse", {"message": "beach sunset"})
                return tools, a, b

    tools, a, b = asyncio.run(run())
    assert tools == {"ask_instinct", "ask_muse", "list_agents"}
    text_a = a.content[0].text
    text_b = b.content[0].text
    assert "Instinct heard: hello" in text_a and "i-1" in text_a
    assert "Muse caption for: beach sunset" in text_b
