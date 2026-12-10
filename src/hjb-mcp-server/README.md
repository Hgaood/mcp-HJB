# HJB agents MCP server

A remote MCP server that lets Claude talk directly to your agents:

- **Instinct**: vibe-coding and assistant agent
- **Muse**: social-media agent

Once it's deployed and added as a custom connector, Claude gets these tools:

| Tool | What it does |
|---|---|
| `ask_instinct(message, conversation_id?, context?)` | Sends a message to Instinct and returns `{agent, reply, conversation_id}` |
| `ask_muse(message, conversation_id?, context?)` | Does the same for Muse |
| `list_agents()` | Shows which agents are configured and, if health URLs are set, whether they're up |

To continue a thread, pass back the `conversation_id` from the previous reply.

## How it calls your agents

Each `ask_*` tool sends a `POST` to the agent's URL with a JSON body:

```json
{ "message": "...", "conversation_id": "optional", "context": "optional" }
```

The API key goes in `Authorization: Bearer <key>`. The server reads the reply from
`reply`, `response`, `answer`, `output`, `text`, `content`, `message`, `result`, or an
OpenAI-style `choices[0].message.content`. If none of those match, it returns the raw
JSON. Every field name can be changed with env vars (see `.env.example`), so you
don't need to edit your agents.

## Deploy on Railway

1. In Railway, create a new service from this GitHub repo.
2. Set **Root Directory** to `src/hjb-mcp-server`. Railway then picks up `railway.json` and the Dockerfile.
3. Add the variables from `.env.example`. At minimum, set `MCP_ACCESS_TOKEN` (generate it with `openssl rand -hex 32`), `INSTINCT_URL` and `MUSE_URL`, plus API keys if your agents need them.
4. Under **Networking**, click **Generate Domain**.
5. Check `https://<your-domain>/health`. It should return `{"ok": true, ...}`.

## Connect it to Claude

1. In Claude, go to **Settings → Connectors → Add custom connector**.
2. Name: `HJB Agents`. URL: `https://<your-domain>/mcp?key=<MCP_ACCESS_TOKEN>`.
3. Enable it in a chat, then ask: "Ask Muse for three caption ideas for…".

Keep the connector URL private, because the key in it is the password. To revoke access, change `MCP_ACCESS_TOKEN` in Railway.

## Agents that run on your computer or in a chat app

The server only talks HTTP. For an agent that runs as a local script, put a small HTTP
endpoint in front of it and expose it with a tunnel such as Cloudflare Tunnel or ngrok,
then use that URL. For an agent you only reach through Telegram or Discord, point the
URL at the agent's backend rather than at the chat app.

## Local development

```bash
pip install -r requirements.txt pytest
python -m pytest -q
HJB_ALLOW_NO_AUTH=1 INSTINCT_URL=http://localhost:9000/chat python -m hjb_mcp_server
```
