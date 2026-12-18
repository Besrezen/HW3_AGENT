"""One explicit, paid benchmark in the application container, after the free tests."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

from experiments.common import eval_parallelism, external_provider
from experiments.compare import compare


async def preflight():
    try:
        provider = external_provider()
        parallelism = eval_parallelism(provider)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    os.environ["LLM_PROVIDER"] = provider
    os.environ["EVAL_PARALLELISM"] = str(parallelism)
    if provider == "gigachat":
        from app.llm.gigachat import client as create_client, probe
    else:
        from app.llm.deepseek import probe
        create_client = httpx.AsyncClient

    try:
        async with create_client() as client:
            status = await probe(client)
    except httpx.HTTPStatusError as exc:
        raise SystemExit(f"{provider} — HTTP {exc.response.status_code}") from None
    except Exception as exc:
        raise SystemExit(f"{provider} — {type(exc).__name__}") from None
    if status != "available":
        raise SystemExit(f"{provider} — нет доступа к выбранной модели.")
    print(f"Проверен {provider}. Параллельных сценариев до {parallelism}.", flush=True)


def run(module, *options):
    command = [sys.executable, "-u", "-m", "experiments." + module, *options]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8") as child:
        first_line = child.stdout.readline().strip()
        print(first_line, flush=True)
        for line in child.stdout:
            print(line, end="", flush=True)
        if child.wait():
            raise SystemExit("Прогон остановлен. Уже записанные попытки остаются в reports/results.")
    path = Path(first_line)
    if not (path / "summary.json").is_file():
        raise SystemExit("Не найден итоговый файл")
    return path


def benchmark():
    asyncio.run(preflight())
    runs = []
    for version in ("baseline", "candidate"):
        path = run("eval", "--config", version)
        summary = json.loads((path / "summary.json").read_text(encoding="utf-8"))
        if not summary["eval"]["operations"]["success"]["passed"]:
            raise SystemExit("Нет ни одного завершённого ответа. Проверьте трассы до следующих вызовов.")
        runs.append(path)
    compare(*runs, runs[1] / "comparison.json")
    # Baseline remains the release version until candidate passes the manual rubric.
    for concurrency in (1, 4, 8):
        runs.append(run("load", "--config", "baseline", "--concurrency", str(concurrency)))
    index = runs[1] / "benchmark.json"
    index.write_text(json.dumps([p.name for p in runs], indent=2) + "\n", encoding="utf-8")
    print(index)


if __name__ == "__main__":
    benchmark()
