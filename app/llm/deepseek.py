"""DeepSeek Chat Completions, including SSE termination and token accounting."""
from app.config import BASE_URL, CFG, KEY, MODEL
from app.errors import AgentError
from app.llm.sse import read_stream


async def probe(client):
    if not KEY:
        return "missing_key"
    response = await client.get(BASE_URL + "/models", headers={"Authorization": f"Bearer {KEY}"}, timeout=5)
    response.raise_for_status()
    return "available" if MODEL in {x["id"] for x in response.json()["data"]} else "model_missing"


async def stream(client, messages, stage, cap, span):
    if not KEY:
        raise AgentError("missing_api_key")
    payload = {
        "model": MODEL, "messages": messages, "max_tokens": cap, "stream": True,
        "temperature": CFG["temperature"], "thinking": {"type": "disabled"},
        "stream_options": {"include_usage": True},
    }
    if stage == "plan":
        payload["response_format"] = {"type": "json_object"}
    async with client.stream(
        "POST", BASE_URL + "/chat/completions", json=payload,
        headers={"Authorization": f"Bearer {KEY}"},
    ) as response:
        async for part in read_stream(response, span):
            yield part
