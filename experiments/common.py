import argparse
import hashlib
import json
import os
import platform
import uuid
from datetime import datetime, timezone
from pathlib import Path


def read_lines(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line]


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append(path, data):
    with path.open("a", encoding="utf-8") as file:
        print(json.dumps(data, ensure_ascii=False), file=file)


def external_provider():
    """Выбрать один внешний API. При явном выборе не переключаться на другой."""
    provider = os.getenv("LLM_PROVIDER", "mock").strip().lower()
    deep = os.getenv("DEEPSEEK_API_KEY", "").strip()
    giga = os.getenv("GIGACHAT_CREDENTIALS", "").strip().removeprefix("Basic ").strip()
    valid = {
        "deepseek": deep.startswith("sk-") and len(deep.split()) == 1,
        "gigachat": len(giga.split()) == 1 and giga.lower() != "basic" and not giga.startswith("sk-"),
    }
    if provider == "mock":
        choices = [name for name, usable in valid.items() if usable]
        if len(choices) == 1:
            return choices[0]
        raise ValueError("Укажите LLM_PROVIDER и ключ выбранного API либо используйте --mock.")
    if not valid.get(provider):
        raise ValueError("Проверьте LLM_PROVIDER и ключ выбранного API. Basic не подходит для DeepSeek.")
    return provider


def eval_parallelism(provider):
    value = os.getenv("EVAL_PARALLELISM", "").strip()
    if not value:
        return 1 if provider == "gigachat" else 4
    if value not in {"1", "2", "3", "4"}:
        raise ValueError("EVAL_PARALLELISM должен быть целым числом от 1 до 4.")
    return int(value)


def denied(row):
    """Отключить новые запросы при отказе доступа. Сохранить измерения по 429."""
    error = row.get("error") or row.get("trace", {}).get("error") or ""
    return row.get("http_status") in (401, 402, 403) or error.endswith(
        ("http_401", "http_402", "http_403", "missing_api_key", "missing_key", "model_missing")
    )


def arguments(load=False):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", choices=["baseline", "candidate"], default="baseline")
    parser.add_argument("--mock", action="store_true", help="Явно выбрать имитатор")
    if load:
        parser.add_argument("--concurrency", type=int, choices=[1, 4, 8], required=True)
    else:
        parser.add_argument("--suite", choices=["all", "dev", "eval", "extra"], default="all")
        parser.add_argument("--resume", help="Каталог незавершённого прогона reports/results/...")
    args = parser.parse_args()
    try:
        args.provider = "mock" if args.mock else external_provider()
        if not load:
            args.parallelism = eval_parallelism(args.provider)
    except ValueError as exc:
        parser.error(str(exc))
    os.environ["ENABLE_TEST_SPACES"] = "1"  # Только процесс эксперимента.
    os.environ["AGENT_CONFIG"] = args.config
    os.environ["LLM_PROVIDER"] = args.provider
    if args.mock:
        os.environ.pop("DEEPSEEK_API_KEY", None)
        os.environ.pop("GIGACHAT_CREDENTIALS", None)
    return args


def start_run(args, label, **metadata):
    from app.config import GIGA_MODEL, MODEL

    model = {"deepseek": MODEL, "gigachat": GIGA_MODEL, "mock": None}[args.provider]
    files = [Path("requirements.txt")] + [p for d in ("app", "domain", "experiments", "data", "config")
             for p in Path(d).rglob("*") if p.is_file() and p.suffix != ".pyc" and not p.name.startswith(".")]
    manifest = {
        **vars(args), **metadata, "python": platform.python_version(), "model_override": model,
        "sha256": {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)},
    }
    root = Path("reports/results")
    resume = manifest.pop("resume", None)
    if resume:
        path = Path(resume)
        if path.resolve().parent != root.resolve() or (path / "summary.json").exists():
            raise SystemExit("Для --resume укажите незавершённый прогон из reports/results.")
        stored = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        stored.pop("started_utc", None)
        if stored != manifest:
            raise SystemExit("Нельзя продолжить прогон с другим кодом, данными, моделью или настройками.")
    else:
        started = datetime.now(timezone.utc)
        run_id = f"{args.provider}-{args.config}-{label}-{started:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
        path = root / run_id
        path.mkdir(parents=True)
        write_json(path / "manifest.json", {**manifest, "started_utc": started.isoformat()})
    print(path, flush=True)
    return path


def request_headers(user_id, space, args, fault=None):
    from app.auth import headers, identity

    result = headers(identity(user_id, space))
    result.update({"X-Config": args.config, "X-Provider": args.provider})
    if fault:
        result["X-Fault"] = fault["type"]
    return result


async def events(response):
    """SSE сервиса передаёт один JSON-объект на событие."""
    name = None
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            yield name, json.loads(line[5:])
            name = None
