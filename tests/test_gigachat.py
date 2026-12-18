"""Use a closed HTTP transport. Neither real API is contacted."""
import asyncio
import json
import time
from uuid import UUID

import httpx
import pytest

from app.errors import AgentError
from app.llm import gigachat
from app.llm.client import generate
from app.tracing import Trace


async def test_fixed_max_oauth_and_stream(monkeypatch):
    monkeypatch.setattr(gigachat, "GIGA_KEY", "unit-basic-key")
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if str(request.url) == gigachat.OAUTH:
            assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
            assert request.headers["Accept"] == "application/json"
            assert UUID(request.headers["RqUID"]).version == 4
            assert request.headers["Authorization"] == "Basic unit-basic-key"
            assert b"scope=GIGACHAT_API_PERS" == request.content
            return httpx.Response(200, json={"access_token": "temporary", "expires_at": int(time.time()+900)*1000})
        assert request.headers["Authorization"] == "Bearer temporary"
        if str(request.url) == gigachat.API + "/models":
            return httpx.Response(200, json={"data": [{"id": "GigaChat-2-Max"}]})
        assert str(request.url) == gigachat.API + "/chat/completions"
        payload = json.loads(request.content)
        assert payload["model"] == "GigaChat-2-Max" and payload["stream"] is True
        assert payload["response_format"]["type"] == "json_schema"
        schema = payload["response_format"]["schema"]["properties"]
        draft = schema["draft"]
        assert draft["additionalProperties"] is False
        assert set(draft["required"]) == {"service_id", "subject", "description", "priority"}
        assert "proposal_id" not in draft["properties"]
        assert schema["calls"]["items"]["properties"]["args"]["additionalProperties"] is False
        sse = ('data: {"choices":[{"delta":{"content":"{}"}}],"model":"GigaChat-2-Max:2.0"}\n\n'
               'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
               '"usage":{"prompt_tokens":12,"completion_tokens":2,"precached_prompt_tokens":4,"total_tokens":14}}\n\n'
               'data: [DONE]\n\n')
        return httpx.Response(200, text=sse)

    async with gigachat.GigaClient(transport=httpx.MockTransport(handler)) as client:
        assert await gigachat.probe(client) == "available"
        trace = Trace("x", "baseline", "gigachat", time.perf_counter())
        assert [x async for x in generate(client, trace, "plan", [], "")] == ["{}"]
        data = trace.finish("completed", None)
        assert data["input_tokens"] == 16 and data["billed_tokens"] == 14
        assert data["cost_rub"] == pytest.approx(14 * 650 / 1e6)
        assert "unit-basic-key" not in str(data) and "temporary" not in str(data)
        assert calls == ["/api/v2/oauth", "/v1/models", "/v1/chat/completions"]


async def test_no_model_substitution():
    stream = gigachat.stream(None, [], "plan", 16, {"model": "unapproved-model"})
    with pytest.raises(AgentError, match="model_not_allowed"):
        await anext(stream)


async def test_one_token_per_concurrent_batch_and_renewal(monkeypatch):
    monkeypatch.setattr(gigachat, "GIGA_KEY", "unit-basic-key")
    seen = []

    async def gateway(request):
        assert request.method == "POST" and str(request.url) == gigachat.OAUTH
        seen.append(UUID(request.headers["RqUID"]))
        await asyncio.sleep(.005)
        return httpx.Response(200, json={"access_token": f"token-{len(seen)}",
                                        "expires_at": int((time.time() + 1800) * 1000)})

    async with gigachat.GigaClient(transport=httpx.MockTransport(gateway)) as client:
        for batch in (1, 2):
            auth = await asyncio.gather(*(client.authorization() for _ in range(12)))
            assert auth == [{"Authorization": f"Bearer token-{batch}"}] * 12
            assert 1798 < client.expires - time.time() <= 1800
            assert len(seen) == batch
            client.expires = time.time() + 59
    assert len(set(seen)) == 2 and all(rid.version == 4 for rid in seen)


async def test_malformed_oauth_response_is_not_cached(monkeypatch):
    monkeypatch.setattr(gigachat, "GIGA_KEY", "unit-basic-key")
    bad = httpx.MockTransport(lambda req: httpx.Response(200, json={"access_token": "must-not-leak"}))
    async with gigachat.GigaClient(transport=bad) as client:
        with pytest.raises(AgentError, match="invalid_oauth_response"):
            await client.authorization()
        assert not client.token and client.expires == 0
