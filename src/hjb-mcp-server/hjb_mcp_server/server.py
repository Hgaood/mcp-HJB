"""Remote MCP server that lets Claude talk to Instinct and Muse over HTTP."""

from __future__ import annotations

import hmac
import os
from typing import Any
from urllib.parse import parse_qs

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

from .agents import AgentConfig, ask_agent, check_agent, load_agents

INSTRUCTIONS = """\
This server connects you to the user's own AI agents.
- Instinct: vibe-coding and general assistant agent.
- Muse: social-media agent (posts, captions, content ideas, scheduling).
Use ask_<agent> to send a message and get the reply. Pass back the conversation_id
from a previous reply to continue the same thread. Use list_agents to see which
agents are configured and reachable."""


def _make_ask_tool(agent: AgentConfig):
    async def ask(
        message: str,
        conversation_id: str | None = None,
        context: str | None = None,
    ) -> dict[str, Any]:
        """Send a message to the agent and return its reply.

        Args:
            message: What to say or ask.
            conversation_id: Optional id from an earlier reply, to continue that conversation.
            context: Optional background the agent should know (files, goals, constraints).
        """
        return await ask_agent(agent, message, conversation_id=conversation_id, context=context)

    ask.__name__ = f"ask_{agent.name}"
    return ask


def build_server(agents: dict[str, AgentConfig] | None = None) -> MCPServer:
    agents = load_agents() if agents is None else agents
    mcp = MCPServer(name="hjb-agents", instructions=INSTRUCTIONS, version="0.1.0")

    for agent in agents.values():
        mcp.add_tool(
            _make_ask_tool(agent),
            name=f"ask_{agent.name}",
            description=(
                f"Send a message to {agent.name.capitalize()}, {agent.description}, and get its reply. "
                "Returns {agent, reply, conversation_id}; pass conversation_id back to continue the thread."
            ),
        )

    async def list_agents() -> list[dict[str, Any]]:
        """List the connected agents, whether each is configured, and its health if a health URL is set."""
        return [await check_agent(a) for a in agents.values()]

    mcp.add_tool(list_agents, name="list_agents")

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "agents": {n: a.configured for n, a in agents.items()}})

    return mcp


class TokenAuthMiddleware:
    """Require MCP_ACCESS_TOKEN as a Bearer header or ?key= query parameter.

    Claude's custom connectors take a URL, so the ?key= form lets you paste
    https://your-app.up.railway.app/mcp?key=YOUR_TOKEN as the connector URL.
    """

    def __init__(self, app, token: str, open_paths: tuple[str, ...] = ("/health",)):
        self.app = app
        self.token = token
        self.open_paths = open_paths

    def _authorized(self, scope) -> bool:
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and hmac.compare_digest(auth[7:].strip(), self.token):
            return True
        query = parse_qs(scope.get("query_string", b"").decode())
        key = (query.get("key") or [""])[0]
        return bool(key) and hmac.compare_digest(key, self.token)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] not in self.open_paths and not self._authorized(scope):
            response = JSONResponse({"error": "unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_app(agents: dict[str, AgentConfig] | None = None, token: str | None = None):
    token = token if token is not None else os.environ.get("MCP_ACCESS_TOKEN", "")
    mcp = build_server(agents)
    app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, host="0.0.0.0")
    if not token:
        if os.environ.get("HJB_ALLOW_NO_AUTH") != "1":
            raise RuntimeError(
                "Set MCP_ACCESS_TOKEN (or HJB_ALLOW_NO_AUTH=1 for local testing only)."
            )
        return app
    return TokenAuthMiddleware(app, token)


def main() -> None:
    import uvicorn

    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
