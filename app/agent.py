"""Bounded planning, read-only execution, then grounded streaming generation."""
from contextlib import aclosing
from uuid import uuid4

from app.db import rag, turns
from app.grounding import check_priority, constrain_plan, normalize_sources
from app.llm.client import context, generate
from app.tools.registry import Tools, validate


async def run(resources, user, body, trace, fault):
    async with resources.pool.connection() as conn:
        with trace.span("history") as span:
            history = await turns.history(conn, user, body.session)
            span["result"] = history
        with trace.span("memory") as span:
            memory = await rag.recall(conn, user, body.text)
            span["result"] = memory

    # No retrieved text or tool output can supply commands to this planner.
    prompt = context("plan", body.text, history)
    raw = "".join([p async for p in generate(resources.llm, trace, "plan", prompt, fault)])
    with trace.span("validate_plan") as span:
        plan = validate(raw)
        span["policy"] = constrain_plan(plan, body.text, history)
        check_priority(plan)
        span["steps"] = len(plan.calls) + 1
    tools = Tools(resources, user, trace, fault)
    results = []
    for call in plan.calls:
        yield "tool", {"name": call.name}
        results.append({"name": call.name, "data": await tools.read(call)})

    if plan.draft:
        with trace.span("proposal") as span:
            # Only the trusted regional API can establish an outage (support_priority v2).
            for item in results:
                status = item["data"]
                if (item["name"] == "get_service_status" and plan.draft.priority == "P2"
                        and status["service_id"] == plan.draft.service_id and status["status"] == "outage"):
                    plan.draft.priority = "P1"
                    span["priority_source"] = status
            proposal = {"proposal_id": uuid4().hex, **plan.draft.model_dump()}
            span["result"] = proposal
        yield "text", {"text": "Проверьте черновик и подтвердите его кнопкой. Следующее сообщение отменит эту карточку."}
        yield "proposal", proposal
        return

    if history and history[-1].get("draft") and not plan.calls:
        yield "text", {"text": "Новая карточка не создана. Предыдущий черновик больше нельзя отправить. "
                                "Чтобы подготовить обращение, опишите проблему и попросите новый черновик."}
        return

    prompt = context("answer", body.text, history, memory, results)
    async with aclosing(generate(resources.llm, trace, "answer", prompt, fault)) as stream:
        async for part in normalize_sources(stream, results):
            yield "text", {"text": part}
