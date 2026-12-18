import asyncio
import json
from contextlib import aclosing, AsyncExitStack

import httpx

from app.config import CFG, GIGA_MODEL, PROMPTS, VERSIONS
from app.errors import AgentError, code, transient
from app.llm import deepseek, gigachat, mock


def context(stage, question, history, memory=None, results=None):
    """Preserve evidence before memory, then fill remaining space with recent pairs."""
    data = dict(question=question, results=results or [], memory=[], history=[])

    def render():
        return [{"role": "system", "content": PROMPTS[stage]},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]

    for target, items in [("memory", memory or []), ("history", reversed(history))]:
        for item in items:
            data[target].append(item)
            if size(render()) > CFG["input_bytes"]:
                data[target].pop()
                break
    data["history"].reverse()
    return render()


def size(messages):
    return len(json.dumps(messages, ensure_ascii=False).encode())


def account(span, text):
    usage = span.pop("usage", {})
    span["input_tokens"] = usage.get("prompt_tokens", (size(span["context"]) + 2) // 3)
    span["output_tokens"] = usage.get("completion_tokens", (len(text.encode()) + 2) // 3)
    span["tokens_source"] = "provider" if usage else "estimated_bytes_div_3"
    price = CFG["price"]
    span["cost_usd"] = None
    if span["model"] == GIGA_MODEL and usage:
        cached = usage.get("precached_prompt_tokens", 0)
        span["cached_tokens"] = cached
        span["input_tokens"] += cached
        span["billed_tokens"] = usage["total_tokens"]
        span["cost_rub"] = usage["total_tokens"] * CFG["gigachat"]["price_per_million_rub"] / 1e6
        span["pricing"] = CFG["gigachat"]
        span["cost_reason"] = "reference_rub"
        return
    if not usage or span["model"] != price["model"]:
        span["cost_reason"] = "no_provider_usage" if not usage else "unknown_tariff"
        return
    hit = usage.get("prompt_cache_hit_tokens", 0)
    span["cached_tokens"] = hit
    span["cost_usd"] = (hit * price["hit"] + (span["input_tokens"] - hit) * price["miss"]
                        + span["output_tokens"] * price["output"]) / 1e6
    span["pricing"] = price


async def generate(client, trace, stage, messages, fault):
    async with AsyncExitStack() as stack:
        if trace.data["provider"] == "gigachat":
            with trace.span("llm_queue", stage=stage):
                await stack.enter_async_context(client.slots)
        async with aclosing(_generate(client, trace, stage, messages, fault)) as chunks:
            async for chunk in chunks:
                yield chunk


async def _generate(client, trace, stage, messages, fault):
    data = trace.data
    for attempt in range(CFG["attempts"]):
        cap = min(CFG[stage + "_tokens"], CFG["request_output_tokens"] - trace.reserved_output)
        length = size(messages)
        if (cap <= 0 or data["llm_calls"] >= CFG["max_llm_calls"] or length > CFG["input_bytes"]
                or trace.input_bytes + length > CFG["request_input_bytes"]):
            raise AgentError("llm_budget", True)
        trace.reserved_output += cap
        trace.input_bytes += length
        data["llm_calls"] += 1
        data["retries"] += int(attempt > 0)
        text = ""
        try:
            with trace.span("llm", stage=stage, model=data["model"], prompt=VERSIONS["prompt"],
                            context=messages, temperature=CFG["temperature"], thinking=False,
                            max_tokens=cap, retry=attempt, ttft_ms=None) as span:
                if data["provider"] == "mock":
                    stream = mock.stream(messages, stage, attempt, fault)
                else:
                    remote = {"deepseek": deepseek, "gigachat": gigachat}[data["provider"]]
                    stream = remote.stream(client, messages, stage, cap, span)
                try:
                    async with aclosing(stream):
                        async for part in stream:
                            if not text and not part.strip():
                                continue
                            if not text:
                                span["ttft_ms"] = round(trace.ms() - span["start_ms"], 3)
                            text += part
                            if len(text) > cap * 12:
                                raise AgentError("output_limit", True)
                            yield part
                    if not text.strip():
                        raise AgentError("empty_generation")
                finally:
                    account(span, text)
                    if stage == "plan":
                        span["plan"] = text
            return
        except httpx.HTTPError as exc:
            # Never splice two generations, even when only a prefix was sent.
            if text or not transient(exc) or attempt + 1 == CFG["attempts"]:
                raise AgentError("llm_" + code(exc)) from exc
            pause = CFG["backoff_s"] * 2**attempt
            if isinstance(exc, httpx.HTTPStatusError):
                value = exc.response.headers.get("retry-after", "")
                if value.isdigit():
                    pause = max(pause, int(value))
            await asyncio.sleep(pause)
