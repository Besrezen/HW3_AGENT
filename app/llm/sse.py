import json

import httpx

from app.errors import AgentError


async def read_stream(response, span, expected=None):
    response.raise_for_status()
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            if span.get("finish_reason") != "stop":
                raise AgentError("incomplete_generation", span.get("finish_reason") == "length")
            return
        try:
            chunk = json.loads(raw)
            if version := chunk.get("model"):
                if expected and version.split(":")[0] != expected:
                    raise AgentError("unexpected_model")
                span["model_version"] = version
            if usage := chunk.get("usage"):
                span["usage"] = usage
            for choice in chunk["choices"]:
                if choice.get("finish_reason"):
                    span["finish_reason"] = choice["finish_reason"]
                if content := choice["delta"].get("content"):
                    if not isinstance(content, str):
                        raise AgentError("malformed_stream")
                    yield content
        except (TypeError, KeyError, ValueError, AttributeError) as exc:
            raise AgentError("malformed_stream") from exc
    raise httpx.ReadError("missing [DONE]")
