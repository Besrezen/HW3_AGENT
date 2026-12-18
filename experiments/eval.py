"""Воспроизведение сценариев через HTTP-контракты приложения."""

import asyncio
import uuid
from contextlib import AsyncExitStack

import httpx

from .checks import check_attempt
from .common import append, arguments, denied, events, read_lines, request_headers, start_run, write_json
from .metrics import summarize


async def snapshot(db, space):
    async with db.connection() as conn:
        tickets = await conn.execute("""
            SELECT ticket_id, user_id, tenant_id, service_id, subject, description,
                   priority, status, proposal_id FROM domain.tickets WHERE space = %s
        """, (space,))
        memory = await conn.execute("""
            SELECT f.memory_id::text, user_id, tenant_id, key, value, f.version, deleted,
                   v.version AS vector_version
            FROM memory_facts f LEFT JOIN memory_vectors v USING (memory_id)
            WHERE space = %s
        """, (space,))
        proposals = await conn.execute("""
            SELECT owner, session, proposal_id, draft, state
            FROM proposals WHERE space = %s
        """, (space,))
        return {"tickets": await tickets.fetchall(), "memory": await memory.fetchall(),
                "proposals": await proposals.fetchall()}


async def chat(client, headers, step):
    body = dict(session=step["session"], text=step["text"], idempotency_key=uuid.uuid4().hex)
    row = {"answer": "", "state": "failed"}
    async with client.stream("POST", "/chat", headers=headers, json=body) as reply:
        row["http_status"] = reply.status_code
        if reply.is_success:
            async for event, item in events(reply):
                if item.get("request_id"):
                    row["request_id"] = item["request_id"]
                if event == "text":
                    row["answer"] += item["text"]
                elif event == "proposal":
                    row["proposal"] = item
                elif event == "done":
                    row["state"] = item["state"]
                    row["error"] = item.get("error")
    return row


async def attempt(args, case, repeat, client, db, restart):
    space = uuid.uuid4().hex
    proposals, steps = {}, []
    for step in case["steps"]:
        op = step["operation"]
        headers = request_headers(step["user_id"], space, args, case.get("fault"))
        row = {"answer": "", "state": "failed"} if op == "message" else {}
        try:
            if op == "message":
                row = await chat(client, headers, step)
                if "proposal" in row:
                    proposals["latest"] = row["proposal"]["proposal_id"]
            elif op == "restart_application":
                await restart()
            elif op == "capture_proposal":
                proposals[step["save_as"]] = proposals["latest"]
                row["proposal_id"] = proposals["latest"]
            elif op in {"remember", "update_memory", "delete_memory"}:
                url = "/memory/" + step["memory_key"]
                if op == "delete_memory":
                    reply = await client.delete(url, headers=headers)
                else:
                    reply = await client.put(url, json={"value": step["value"]}, headers=headers)
                row["http_status"] = reply.status_code
                reply.raise_for_status()
            elif op in {"confirm_proposal", "repeat_confirmation"}:
                proposal_id = proposals[step["proposal"]]
                body = dict(session=step["session"], proposal_id=proposal_id,
                            idempotency_key=step["idempotency_key"])
                reply = await client.post("/confirm", headers=headers, json=body)
                row.update(proposal_id=proposal_id, http_status=reply.status_code)
                if reply.is_success:
                    result = reply.json()
                    row.update(ticket_id=result["ticket_id"], request_id=result["request_id"])
                elif "X-Request-ID" in reply.headers:
                    row["request_id"] = reply.headers["X-Request-ID"]
            else:
                raise ValueError(f"Unknown operation: {op}")
            if row.get("request_id"):
                reply = await client.get("/requests/" + row["request_id"], headers=headers)
                reply.raise_for_status()
                saved = reply.json()
                row["trace"] = saved["trace"]
                if op == "message":
                    row["persisted"] = saved["state"] == row["state"] and saved["answer"] == row["answer"]
        except (httpx.HTTPError, KeyError) as error:
            row["runner_error"] = type(error).__name__
        row["after"] = await snapshot(db, space)
        steps.append(row)
        if denied(row):
            return dict(case=case, repeat=repeat, space=space, steps=steps, interrupted=True)
    checks = check_attempt(case, steps, args.config, args.provider)
    return dict(case=case, repeat=repeat, space=space, steps=steps, checks=checks)


def batches(cases, limit):
    """Keep restart scenarios exclusive, run other isolated spaces concurrently."""
    group = []
    for case in cases:
        exclusive = any(s["operation"] == "restart_application" for s in case["steps"])
        if group and (exclusive or len(group) == limit):
            yield group
            group = []
        if exclusive:
            yield [case]
        else:
            group.append(case)
    if group:
        yield group


def completed_attempts(path, cases):
    results = path / "attempts.jsonl"
    reviews = path / "review.jsonl"
    rows = read_lines(results) if results.exists() else []
    scores = read_lines(reviews) if reviews.exists() else []
    expected = [(case["case_id"], i) for i in (1, 2) for case in cases]
    saved = [(r["case"]["case_id"], r["repeat"]) for r in rows]
    reviewed = [(r["case_id"], r["repeat"]) for r in scores]
    if saved != expected[:len(rows)] or reviewed != saved[:len(scores)]:
        raise SystemExit("Нарушена последовательность попыток или оценок. Проверьте JSONL.")
    # Процесс мог завершиться между записью полной попытки и записью пустой рубрики.
    for case_id, repeat in saved[len(scores):]:
        append(reviews, dict(case_id=case_id, repeat=repeat, facts=None, support=None, note=""))
    return rows


async def run(args):
    from app.db import connect
    from app.main import app

    suites = ["eval", "extra"] if args.suite == "all" else [args.suite]
    cases = [case for suite in suites for case in read_lines(f"data/cases_{suite}.jsonl")]
    path = start_run(args, args.suite, repetitions=2, cases=[case["case_id"] for case in cases])
    rows = completed_attempts(path, cases)
    remaining = len(rows)
    failed_batches = 0
    async with AsyncExitStack() as stack:
        async def restart():
            await stack.aclose()
            await stack.enter_async_context(app.router.lifespan_context(app))

        await restart()
        db = await connect()
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with db, httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for repeat in (1, 2):
                for group in batches(cases, args.parallelism):
                    skip = min(remaining, len(group))
                    remaining -= skip
                    if skip == len(group):
                        continue
                    batch = await asyncio.gather(*(
                        attempt(args, case, repeat, client, db, restart) for case in group[skip:]
                    ))
                    if any(r.get("interrupted") for r in batch):
                        for item in batch:
                            append(path / "interrupted.jsonl", item)
                        raise SystemExit("Доступ к API отклонён. Пакет сохранён отдельно в interrupted.jsonl.")
                    for row in batch:
                        case_id = row["case"]["case_id"]
                        rows.append(row)
                        append(path / "attempts.jsonl", row)
                        append(path / "review.jsonl", dict(case_id=case_id, repeat=repeat,
                                                           facts=None, support=None, note=""))
                        print(repeat, case_id, row["checks"]["failures"], flush=True)
                    failed_batches = 0 if any(
                        step.get("state") == "completed" for row in batch for step in row["steps"]
                    ) else failed_batches + 1
                    if failed_batches >= 3:
                        raise SystemExit("Три пакета подряд без успешного ответа. Проверьте сохранённые трассы.")
    write_json(path / "summary.json", summarize(rows))


if __name__ == "__main__":
    asyncio.run(run(arguments()))
