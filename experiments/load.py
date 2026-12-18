"""Нагрузочный прогон на отдельном HTTP-порту того же приложения."""

import asyncio
import socket
import time
import uuid
from contextlib import asynccontextmanager

import httpx

from .common import append, arguments, denied, events, request_headers, start_run, write_json
from .metrics import operations

MIX = [
    "Сколько дней хранится корзина на Team?",
    "Какой у моей организации сейчас тариф?",
    "Есть ли сейчас проблема с загрузкой у нас?",
    "Разрешён ли файл 1200 МиБ по нашему текущему тарифу?",
    "На Team история файла — 30 дней или 30 версий?",
]


@asynccontextmanager
async def local_client():
    import uvicorn

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config("app.main:app", log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Не удалось запустить тестовый HTTP-сервер")
                await asyncio.sleep(0.05)
            async with httpx.AsyncClient(base_url=url, timeout=180, trust_env=False) as client:
                yield client
        finally:
            server.should_exit = True
            await task


async def request(client, args, index, warmup):
    space = uuid.uuid4().hex
    headers = request_headers("alice", space, args)
    body = {"session": "load", "text": MIX[index % len(MIX)], "idempotency_key": space}
    row = dict(index=index, space=space, warmup=warmup, text=body["text"], state="failed",
               ttft_ms=None, request_id=None, answer_chars=0)
    start = time.perf_counter()
    try:
        async with client.stream("POST", "/chat", headers=headers, json=body) as response:
            row["http_status"] = response.status_code
            response.raise_for_status()
            async for event, item in events(response):
                if item.get("request_id"):
                    row["request_id"] = item["request_id"]
                if event == "text":
                    if row["ttft_ms"] is None and item["text"].strip():
                        row["ttft_ms"] = (time.perf_counter() - start) * 1000
                    row["answer_chars"] += len(item["text"])
                elif event == "done":
                    row["state"] = item["state"]
                    row["error"] = item.get("error")
        if row["state"] == "completed" and row["ttft_ms"] is None:
            row.update(state="failed", error="missing_text")
    except (httpx.HTTPError, ValueError, KeyError) as error:
        row.update(state="failed", error=type(error).__name__)
    row["duration_ms"] = (time.perf_counter() - start) * 1000
    return row


async def run(args):
    path = start_run(args, f"load{args.concurrency}", mix=MIX, count=30, warmup=1)
    async with local_client() as client:
        warmup = await request(client, args, 0, True)
        slots = asyncio.Semaphore(args.concurrency)
        stop = asyncio.Event()
        if denied(warmup):
            stop.set()

        async def worker(index):
            async with slots:
                if stop.is_set():
                    return None
                result = await request(client, args, index, False)
                if denied(result):
                    stop.set()
                return result

        start = time.perf_counter()
        completed = await asyncio.gather(*(worker(i) for i in range(30)))
        duration = time.perf_counter() - start
        batch = [r for r in completed if r is not None]
        # Журнал читается после всего замера, без конкуренции с нагрузкой.
        for row in [warmup, *batch]:
            if row["request_id"]:
                headers = request_headers("alice", row["space"], args)
                reply = await client.get(f"/requests/{row['request_id']}", headers=headers)
                if reply.is_success:
                    trace = reply.json()["trace"]
                    if trace["config"] != args.config or trace["provider"] != args.provider:
                        raise ValueError("Конфигурация приложения не совпадает с заявленной")
                    row["trace"] = trace
            append(path / "requests.jsonl", row)
        if stop.is_set():
            raise SystemExit("Доступ к API отклонён. Неполные измерения сохранены в requests.jsonl.")
    summary = operations(batch)
    summary.update(concurrency=args.concurrency, warmup_state=warmup["state"],
                   wall_seconds=duration, requests_per_second=len(batch) / duration,
                   successes_per_second=summary["states"].get("completed", 0) / duration)
    write_json(path / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    asyncio.run(run(arguments(load=True)))
