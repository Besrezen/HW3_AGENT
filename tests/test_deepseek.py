"""No internet access. Check the real adapter with byte-for-byte SSE fixtures."""
import json
import time

import httpx
import pytest

from app.errors import AgentError
from app.llm import deepseek
from app.llm.client import generate
from app.tracing import Trace


def data(chunk):
    return "data: " + json.dumps(chunk) + "\n\n"


async def test_real_wire_and_usage(monkeypatch):
    monkeypatch.setattr(deepseek, "KEY", "test-bearer")
    reply = data({"choices": [{"delta": {"role": "assistant", "content": ""}}]})
    reply += data({"choices": [{"delta": {"content": '{"calls":[]}'}}]})
    reply += data({"choices": [{"delta": {}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 25, "prompt_cache_hit_tokens": 10, "completion_tokens": 8}})
    reply += "data: [DONE]\n\n"

    def handler(request):
        assert request.url.path == "/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-bearer"
        payload = json.loads(request.content)
        assert payload["stream"] and payload["stream_options"]["include_usage"]
        assert payload["response_format"]["type"] == "json_object"
        assert payload["thinking"]["type"] == "disabled"
        return httpx.Response(200, text=reply)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tr = Trace("id", "baseline", "deepseek", time.perf_counter())
        tr.data["model"] = "deepseek-flash"
        messages = [{"role": "user", "content": "json"}]
        assert [p async for p in generate(client, tr, "plan", messages, "")] == ['{"calls":[]}']
    snapshot = tr.finish("completed", None)
    assert snapshot["input_tokens"] == 25 and snapshot["output_tokens"] == 8
    assert snapshot["cost_usd"] == pytest.approx((10 * .006 + 15 * .3 + 8 * 1.2) / 1e6)
    assert "test-bearer" not in str(snapshot)


async def test_partial_sse_not_retried(monkeypatch):
    monkeypatch.setattr(deepseek, "KEY", "test-bearer")
    reply = data({"choices": [{"delta": {"content": "Начало"}}]})
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=reply))
    async with httpx.AsyncClient(transport=transport) as client:
        tr = Trace("id", "candidate", "deepseek", time.perf_counter())
        stream = generate(client, tr, "answer", [], "")
        assert await anext(stream) == "Начало"
        with pytest.raises(AgentError, match="llm_transport"):
            await anext(stream)
    assert tr.data["llm_calls"] == 1 and tr.data["retries"] == 0
