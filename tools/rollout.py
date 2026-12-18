"""Probe the live application after each container replacement. Use only a fresh demo thread."""
import json
import sys
from pathlib import Path
from uuid import uuid4

import httpx

from app.auth import headers, identity

session, variant, index = sys.argv[1:]
with httpx.Client(base_url="http://127.0.0.1:8000", headers=headers(identity("alice")), timeout=15) as api:
    ready = api.get("/ready").raise_for_status().json()
    assert ready["config"] == variant and ready["provider"] == "mock"
    turn = api.post("/chat", json={
        "session": session, "text": "Сколько дней хранится корзина на Team?", "idempotency_key": uuid4().hex
    }).raise_for_status()
    rid = turn.headers["X-Request-ID"]
    row = api.get("/requests/" + rid).raise_for_status().json()
    assert row["state"] == "completed" and row["config"] == variant
    spans = row["trace"]["spans"]
    history = next(s["result"] for s in spans if s["name"] == "history")
    assert len(history) == int(index)
    entry = dict(session=session, request_id=rid, config=variant, timestamp=row["created_at"],
                 versions=row["trace"]["versions"], provider=row["trace"]["provider"],
                 history_pairs=len(history), answer=row["answer"])
    path = Path("reports/results") / (session + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        print(json.dumps(entry, ensure_ascii=False), file=file)
    print(path, variant, rid, len(history), "history pairs")
