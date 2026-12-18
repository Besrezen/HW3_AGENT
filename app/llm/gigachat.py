"""GigaChat Max only. The OAuth credentials never leave the token endpoint."""
import asyncio
import ssl
import time
from uuid import uuid4

import httpx

from app.config import CFG, GIGA_KEY, GIGA_MODEL, GIGA_SCOPE
from app.errors import AgentError
from app.llm.sse import read_stream

OAUTH = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
API = "https://api.giga.chat/v1"
PLAN = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "calls": {
                "type": "array", "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "enum": [
                            "get_account", "search_knowledge", "get_ticket", "get_service_status",
                        ]},
                        "args": {
                            "type": "object", "additionalProperties": False,
                            "properties": {k: {"type": "string"} for k in ("query", "service_id", "ticket_id")},
                        },
                    },
                    "required": ["name", "args"],
                },
            },
            "draft": {
                "type": ["object", "null"], "additionalProperties": False,
                "properties": {
                    "service_id": {"type": "string", "enum": ["upload", "search", "auth"]},
                    "subject": {"type": "string"},
                    "description": {"type": "string"},
                    "priority": {"type": "string", "enum": ["P2", "P3"]},
                },
                "required": ["service_id", "subject", "description", "priority"],
            },
        },
        "required": ["calls", "draft"],
    },
}


class GigaClient(httpx.AsyncClient):
    def __init__(self, **options):
        ctx = ssl.create_default_context()
        for kind in ("root", "sub"):
            ctx.load_verify_locations(cafile=f"config/russian_trusted_{kind}_ca_pem.crt")
        super().__init__(verify=ctx, trust_env=False, timeout=CFG["llm_timeout_s"], **options)
        self.slots = asyncio.Semaphore(CFG["gigachat"]["parallel"])
        self.refresh = asyncio.Lock()
        self.next_oauth = 0.0
        self.token = ""
        self.expires = 0

    async def authorization(self):
        if not GIGA_KEY or GIGA_KEY.startswith("sk-"):
            raise AgentError("missing_api_key")
        if GIGA_SCOPE not in {"GIGACHAT_API_PERS", "GIGACHAT_API_B2B", "GIGACHAT_API_CORP"}:
            raise AgentError("invalid_scope")
        async with self.refresh:
            if time.time() + 60 >= self.expires:
                # Bound bursts even if the gateway rejects credentials immediately.
                delay = self.next_oauth - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                self.next_oauth = time.monotonic() + 0.1
                response = await self.post(
                    OAUTH, data={"scope": GIGA_SCOPE},
                    headers={"Authorization": "Basic " + GIGA_KEY, "RqUID": str(uuid4()),
                             "Accept": "application/json"},
                )
                response.raise_for_status()
                try:
                    body = response.json()
                    token, expires = body["access_token"], body["expires_at"]
                    if not isinstance(token, str) or not token or type(expires) is not int or expires <= time.time() * 1000:
                        raise ValueError
                except (KeyError, TypeError, ValueError):
                    raise AgentError("invalid_oauth_response") from None
                self.token, self.expires = token, expires / 1000
            return {"Authorization": "Bearer " + self.token}


def client():
    return GigaClient()


async def probe(client):
    if not GIGA_KEY:
        return "missing_key"
    response = await client.get(API + "/models", headers=await client.authorization(), timeout=6)
    response.raise_for_status()
    return "available" if GIGA_MODEL in {x["id"] for x in response.json()["data"]} else "model_missing"


async def stream(client, messages, stage, cap, span):
    if GIGA_MODEL != "GigaChat-2-Max" or span["model"] != GIGA_MODEL:
        raise AgentError("model_not_allowed")
    payload = {"model": GIGA_MODEL, "messages": messages, "stream": True,
               "temperature": CFG["temperature"], "max_tokens": cap}
    if stage == "plan":
        payload["response_format"] = PLAN
    async with client.stream(
        "POST", API + "/chat/completions", json=payload, headers=await client.authorization(),
    ) as response:
        if response.status_code == 401:
            client.expires = 0
        async for part in read_stream(response, span, expected=GIGA_MODEL):
            yield part
