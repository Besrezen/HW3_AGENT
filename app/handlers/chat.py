"""SSE lifecycle and explicit confirmation endpoint."""
import asyncio
import json
import logging
from contextlib import aclosing
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from app import agent
from app.auth import User, authenticate
from app.config import CFG, CONFIG, PROVIDER
from app.db import turns
from app.errors import AgentError, code
from app.tools.registry import Tools
from app.tools.schemas import Contract
from app.tracing import Trace

router = APIRouter()
Actor = Annotated[User, Depends(authenticate)]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class Turn(Contract):
    session: Key
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")


class Message(Turn):
    text: str = Field(min_length=1, max_length=2000)


class Confirmation(Turn):
    proposal_id: Key


class Fact(Contract):
    value: str = Field(min_length=1, max_length=500)


def options(user: Actor, x_config: Literal["baseline", "candidate"] | None = Header(None),
            x_provider: Literal["gigachat", "deepseek", "mock"] | None = Header(None),
            x_fault: str = Header("")):
    if user.space == "live" and (x_config or x_provider or x_fault):
        raise HTTPException(403, "Тестовые настройки отключены")
    if x_provider and x_provider not in {"mock", PROVIDER}:
        raise HTTPException(403, "Смена внешнего провайдера через HTTP запрещена")
    return x_config or CONFIG, x_provider or PROVIDER, x_fault


Options = Annotated[tuple, Depends(options)]


def event(name, data):
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def replay(row):
    if row["answer"]:
        yield event("text", {"text": row["answer"]})
    if row["result"]:
        yield event("proposal", row["result"])
    yield event("done", {**{k: row[k] for k in ("request_id", "state", "error")}, "replay": True})


class ChatStream(StreamingResponse):
    async def stream_response(self, send):
        # Also close the generator if cancellation happens while sending a chunk.
        try:
            await super().stream_response(send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


async def stream(resources, user, body, trace, fault):
    rid = trace.data["request_id"]
    state, error = "cancelled", "cancelled"
    parts, proposal = [], None
    try:
        async with asyncio.timeout(max(0, CFG["deadline_s"] - trace.ms() / 1000)):
            yield event("start", {"request_id": rid, "config": trace.data["config"]})
            async with resources.slots, aclosing(agent.run(resources, user, body, trace, fault)) as events:
                with trace.span("stream") as span:
                    async for name, payload in events:
                        if name == "proposal":
                            proposal = payload
                            continue  # Expose an actionable id only after the commit.
                        if name == "text":
                            if trace.data["ttft_ms"] is None and payload["text"].strip():
                                trace.data["ttft_ms"] = trace.ms()
                            parts.append(payload["text"])
                            span["chunks"] = len(parts)
                        yield event(name, payload)
        state, error = "completed", None
    except AgentError as exc:
        state, error = ("limited" if exc.limited else "failed"), exc.code
    except TimeoutError:
        state, error = "limited", "deadline"
    except Exception as exc:
        logging.error("request %s: %s", rid, type(exc).__name__)
        state, error = "failed", code(exc)
    finally:
        with anyio.CancelScope(shield=True):
            await turns.finish(resources.pool, trace, state, error, "".join(parts),
                               proposal if state == "completed" else None)
    if state == "completed" and proposal:
        yield event("proposal", proposal)
    yield event("done", {"request_id": rid, "state": state, "error": error})


@router.post("/chat")
async def chat(request: Request, body: Message, user: Actor, settings: Options):
    resources = request.app.state
    config, provider, fault = settings
    rid, row = await turns.begin(resources.pool, user, body, config, "chat")
    trace = Trace(rid, config, provider, request.state.start)
    return ChatStream(replay(row) if row else stream(resources, user, body, trace, fault),
                      media_type="text/event-stream",
                      headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Request-ID": rid})


@router.post("/confirm")
async def confirm(request: Request, body: Confirmation, user: Actor, settings: Options):
    resources = request.app.state
    config, provider, fault = settings
    rid, row = await turns.begin(resources.pool, user, body, config, "confirm")
    if row:
        if row["state"] != "completed":
            raise HTTPException(409, row["error"])
        return {**row["result"], "request_id": rid}
    trace = Trace(rid, config, provider, request.state.start)
    state, error, result = "cancelled", "cancelled", None
    try:
        async with asyncio.timeout(max(0, CFG["deadline_s"] - trace.ms() / 1000)), resources.slots:
            with trace.span("proposal", proposal_id=body.proposal_id):
                item = await turns.claim(resources.pool, user, body.session, body.proposal_id)
                if not item:
                    raise AgentError("invalid_proposal")
            result = item["ticket"] or await Tools(resources, user, trace, fault).confirm(
                body.proposal_id, item["draft"])
            state, error = "completed", None
    except Exception as exc:
        error = code(exc)
        state = "limited" if isinstance(exc, TimeoutError) or getattr(exc, "limited", False) else "failed"
        raise HTTPException(409 if error == "invalid_proposal" else 503, error,
                            headers={"X-Request-ID": rid}) from exc
    finally:
        with anyio.CancelScope(shield=True):
            await turns.finish(resources.pool, trace, state, error,
                               result["ticket_id"] if result else "", result, body.proposal_id)
    return {**result, "request_id": rid}


@router.get("/requests")
async def recent(request: Request, user: Actor):
    return await turns.read(request.app.state.pool, user)


@router.get("/requests/{request_id}")
async def lookup(request: Request, user: Actor, request_id: Key):
    return await turns.read(request.app.state.pool, user, request_id)


@router.put("/memory/{key}")
async def remember(request: Request, user: Actor, key: Key, body: Fact):
    return await turns.change_memory(request.app.state.pool, user, key, body.value)


@router.delete("/memory/{key}")
async def forget(request: Request, user: Actor, key: Key):
    return await turns.change_memory(request.app.state.pool, user, key)
