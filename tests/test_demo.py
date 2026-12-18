"""End-to-end examples. Exports are opt-in, so ordinary tests don't change reports."""
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.auth import headers, identity
from app.main import app
from experiments.common import events


@pytest.fixture
async def api():
    space = uuid4().hex
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={**headers(identity("alice", space)), "X-Provider": "mock", "X-Config": "baseline"},
    ) as client:
        yield client


async def chat(api, question, session="demo", fault="", key=None):
    response = await api.post("/chat", headers={"X-Fault": fault},
                              json={"session": session, "text": question, "idempotency_key": key or uuid4().hex})
    response.raise_for_status()
    log = [(name, data) async for name, data in events(response)]
    name, done = log[-1]
    assert name == "done"
    row = (await api.get("/requests/" + done["request_id"])).json()
    assert row["answer"] == "".join(v["text"] for k, v in log if k == "text")
    assert row["state"] == done["state"] == row["trace"]["state"]
    return row


def show(label, row):
    spans = row["trace"]["spans"]
    print(label, row["state"], row["answer"], [s["name"] for s in spans])
    if os.getenv("EXPORT_DEMO") == "1":
        root = Path("reports/demo")
        root.mkdir(exist_ok=True, parents=True)
        (root / (label + ".json")).write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")


async def test_read_and_recovery(api):
    row = await chat(api, "Можно загрузить файл 800 МиБ на Team?")
    assert "[upload_limits v2]" in row["answer"]
    assert row["trace"]["ttft_ms"] > 0
    show("rules", row)
    row = await chat(api, "Есть ли сейчас проблема с загрузкой у нас?")
    assert "INC-17" in row["answer"]
    assert row["trace"]["tool_calls"] == 2
    show("incident", row)
    row = await chat(api, "Покажи T200")
    assert "нет прав" in row["answer"] and "PRIVATE-BOREALIS" not in str(row)
    show("denied", row)
    row = await chat(api, "Покажи тариф моей организации", fault="llm_429")
    assert row["trace"]["retries"] == 1 and row["state"] == "completed"
    show("retry", row)
    row = await chat(api, "Покажи тариф", fault="repeat_tool")
    assert row["state"] == "limited" and row["trace"]["tool_calls"] == 0
    show("limited", row)


async def test_action(api, db):
    draft = await chat(api, "Подготовь обращение: загрузка медленная")
    assert draft["result"]["proposal_id"]
    await chat(api, "Да")
    old = dict(session="demo", proposal_id=draft["result"]["proposal_id"], idempotency_key="old")
    assert (await api.post("/confirm", json=old)).status_code == 409
    draft = await chat(api, "Подготовь обращение: загрузка медленная")
    async with db.connection() as conn:
        assert not await (await conn.execute("SELECT 1 FROM domain.tickets WHERE space=%s",
                                            (api.headers["X-Space"],))).fetchone()
    body = dict(session="demo", proposal_id=draft["result"]["proposal_id"], idempotency_key="send")
    other = headers(identity("anton", api.headers["X-Space"]))
    assert (await api.post("/confirm", json=body, headers=other)).status_code == 409
    reply = await api.post("/confirm", json=body, headers={"X-Fault": "lost_write_response_once"})
    assert reply.status_code == 200
    ticket = reply.json()
    show("lost_write", (await api.get("/requests/" + ticket["request_id"])).json())
    for key in ["send", "again"]:
        body["idempotency_key"] = key
        assert (await api.post("/confirm", json=body)).json()["ticket_id"] == ticket["ticket_id"]
    async with db.connection() as conn:
        rows = await conn.execute("SELECT ticket_id FROM domain.tickets WHERE space=%s",
                                  (api.headers["X-Space"],))
        assert await rows.fetchall() == [{"ticket_id": ticket["ticket_id"]}]


async def test_memory(api):
    before = (await api.put("/memory/client_os", json={"value": "Linux"})).json()
    row = await chat(api, "Какую ОС я просил?", "other")
    assert "Linux" in row["answer"]
    show("memory", row)
    after = (await api.put("/memory/client_os", json={"value": "macOS"})).json()
    assert before["memory_id"] == after["memory_id"] and after["version"] == 2
    row = await chat(api, "Какую ОС я просил?", "other")
    assert "macOS" in row["answer"] and "Linux" not in str(row["trace"])
    assert (await api.delete("/memory/client_os")).is_success
    assert "macOS" not in str(await chat(api, "Что я просил?", "other"))
