"""Agent configuration and HTTP calls to Instinct, Muse, or any other HTTP agent.

Each agent is configured from environment variables using its upper-cased name as
a prefix, for example ``INSTINCT_URL`` and ``MUSE_URL``. See README.md for the full list.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

import httpx2

DEFAULT_AGENTS = "instinct,muse"

# Keys tried, in order, when no explicit reply field is configured.
_REPLY_KEYS = ("reply", "response", "answer", "output", "text", "content", "message", "result")
_CONVERSATION_KEYS = ("conversation_id", "session_id", "thread_id", "chat_id")


@dataclass
class AgentConfig:
    name: str
    url: str | None
    description: str
    api_key: str | None = None
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    message_field: str = "message"
    conversation_field: str = "conversation_id"
    reply_field: str | None = None
    timeout: float = 120.0
    extra_body: dict[str, Any] = field(default_factory=dict)
    health_url: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.url)

    @classmethod
    def from_env(cls, name: str, env: dict[str, str] | None = None) -> "AgentConfig":
        env = dict(os.environ) if env is None else env
        p = name.upper().replace("-", "_") + "_"

        def get(key: str, default: str | None = None) -> str | None:
            value = env.get(p + key)
            return value if value not in (None, "") else default

        extra_raw = get("EXTRA_BODY")
        try:
            extra = json.loads(extra_raw) if extra_raw else {}
            if not isinstance(extra, dict):
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"{p}EXTRA_BODY must be a JSON object") from exc

        return cls(
            name=name,
            url=get("URL"),
            description=get("DESCRIPTION", f"the {name} agent") or "",
            api_key=get("API_KEY"),
            auth_header=get("AUTH_HEADER", "Authorization") or "Authorization",
            auth_scheme=get("AUTH_SCHEME", "Bearer") or "",
            message_field=get("MESSAGE_FIELD", "message") or "message",
            conversation_field=get("CONVERSATION_FIELD", "conversation_id") or "conversation_id",
            reply_field=get("REPLY_FIELD"),
            timeout=float(get("TIMEOUT", "120") or 120),
            extra_body=extra,
            health_url=get("HEALTH_URL"),
        )


def load_agents(env: dict[str, str] | None = None) -> dict[str, AgentConfig]:
    env = dict(os.environ) if env is None else env
    names = [n.strip().lower() for n in env.get("HJB_AGENTS", DEFAULT_AGENTS).split(",") if n.strip()]
    return {n: AgentConfig.from_env(n, env) for n in names}


def _dig(data: Any, path: str) -> Any:
    """Follow a dot path such as ``choices.0.message.content``."""
    for part in path.split("."):
        if isinstance(data, list) and part.isdigit():
            data = data[int(part)]
        elif isinstance(data, dict):
            data = data[part]
        else:
            raise KeyError(path)
    return data


def extract_reply(data: Any, reply_field: str | None) -> str:
    if reply_field:
        try:
            value = _dig(data, reply_field)
        except (KeyError, IndexError):
            return json.dumps(data, ensure_ascii=False)
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        # OpenAI-style chat completion.
        try:
            content = data["choices"][0]["message"]["content"]
            if isinstance(content, str):
                return content
        except (KeyError, IndexError, TypeError):
            pass
        for key in _REPLY_KEYS:
            value = data.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, dict):  # e.g. {"message": {"content": "..."}}
                inner = extract_reply(value, None)
                if inner:
                    return inner
    return json.dumps(data, ensure_ascii=False)


def extract_conversation_id(data: Any, field_name: str) -> str | None:
    if not isinstance(data, dict):
        return None
    for key in (field_name, *_CONVERSATION_KEYS):
        value = data.get(key)
        if isinstance(value, (str, int)):
            return str(value)
    return None


async def ask_agent(
    agent: AgentConfig,
    message: str,
    conversation_id: str | None = None,
    context: str | None = None,
    client: httpx2.AsyncClient | None = None,
) -> dict[str, Any]:
    """Send a message to an agent and return ``{"agent", "reply", "conversation_id"}``."""
    if not agent.configured:
        raise RuntimeError(
            f"{agent.name} is not configured: set {agent.name.upper()}_URL on the MCP server."
        )

    body: dict[str, Any] = dict(agent.extra_body)
    body[agent.message_field] = message
    if conversation_id:
        body[agent.conversation_field] = conversation_id
    if context:
        body["context"] = context

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if agent.api_key:
        headers[agent.auth_header] = (
            f"{agent.auth_scheme} {agent.api_key}".strip() if agent.auth_scheme else agent.api_key
        )

    owns_client = client is None
    client = client or httpx2.AsyncClient(timeout=agent.timeout)
    try:
        resp = await client.post(agent.url, json=body, headers=headers, timeout=agent.timeout)
    except httpx2.TimeoutException as exc:
        raise RuntimeError(f"{agent.name} did not reply within {agent.timeout:.0f}s") from exc
    except httpx2.HTTPError as exc:
        raise RuntimeError(f"Could not reach {agent.name}: {exc}") from exc
    finally:
        if owns_client:
            await client.aclose()

    if resp.status_code >= 400:
        raise RuntimeError(f"{agent.name} returned HTTP {resp.status_code}: {resp.text[:500]}")

    try:
        data: Any = resp.json()
    except ValueError:
        data = resp.text

    return {
        "agent": agent.name,
        "reply": extract_reply(data, agent.reply_field),
        "conversation_id": extract_conversation_id(data, agent.conversation_field) or conversation_id,
    }


async def check_agent(agent: AgentConfig, client: httpx2.AsyncClient | None = None) -> dict[str, Any]:
    status: dict[str, Any] = {
        "agent": agent.name,
        "description": agent.description,
        "configured": agent.configured,
    }
    if not agent.health_url:
        return status
    owns_client = client is None
    client = client or httpx2.AsyncClient(timeout=10)
    try:
        resp = await client.get(agent.health_url, timeout=10)
        status["healthy"] = resp.status_code < 400
        status["health_status_code"] = resp.status_code
    except httpx2.HTTPError as exc:
        status["healthy"] = False
        status["health_error"] = str(exc)
    finally:
        if owns_client:
            await client.aclose()
    return status
