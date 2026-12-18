import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from app.auth import headers, identity, token
from app.config import CFG
from app.errors import AgentError
from app.llm.client import context
from app.main import app
from app.tools.registry import validate
from experiments.common import events
from experiments.load import local_client
from tests.test_demo import api, chat


@pytest.mark.parametrize("fault,reason", [
    ("invalid_tool", "invalid_arguments"), ("unknown_tool", "unknown_tool"),
    ("llm_always_500", "llm_http_503"), ("tool_500", "tool_http_503"),
    ("vector_unavailable", "vector_unavailable"), ("partial", "llm_transport"),
])
async def test_faults(api, fault, reason):
    row = await chat(api, "Размер файла по нашему тарифу?", fault=fault)
    assert row["state"] == "failed"
    trace = row["trace"]
    assert trace["error"] == reason
    if fault == "partial":
        assert row["answer"] and trace["ttft_ms"] and not trace["retries"]
    else:
        assert trace["ttft_ms"] is None
    again = await chat(api, "Привет")
    assert not next(s for s in again["trace"]["spans"] if s["name"] == "history")["result"]


@pytest.mark.parametrize("fault", ["llm_500", "llm_timeout"])
async def test_retry(api, fault):
    trace = (await chat(api, "Наш тариф?", fault=fault))["trace"]
    assert trace["state"] == "completed" and trace["retries"] == 1
    assert trace["llm_calls"] == 3 and trace["tool_calls"] == 1
    assert trace["cost_usd"] is None


async def test_auth_and_idempotency(api):
    first = await chat(api, "Привет", key="reuse")
    assert first == await chat(api, "Привет", key="reuse")
    body = {"session": "demo", "text": "другое", "idempotency_key": "reuse"}
    assert (await api.post("/chat", json=body)).status_code == 409
    assert (await api.get("/requests", headers={"Authorization": "Bearer fake"})).status_code == 401
    assert (await api.post("/chat", json=body, headers={"X-Space": "live"})).status_code == 403
    assert (await api.post("/chat", json={**body, "user_id": "olga"})).status_code == 422
    for uid in ["olga", "anton", "boris"]:
        other = headers(identity(uid, api.headers["X-Space"]))
        response = await api.get("/requests/" + first["request_id"], headers=other)
        assert response.status_code == 404


async def test_modified_proposal(api):
    old = await chat(api, "Подготовь обращение: вход завис")
    new = await chat(api, "Измени текст: вход завис после обновления")
    assert new["result"]["proposal_id"] != old["result"]["proposal_id"]
    for row, session in [(old, "demo"), (new, "another")]:
        body = dict(session=session, proposal_id=row["result"]["proposal_id"], idempotency_key=uuid4().hex)
        assert (await api.post("/confirm", json=body)).status_code == 409


@pytest.mark.parametrize("fault", ["", "invalid_tool", "llm_always_500"])
async def test_pending_card_expires_even_without_new_draft(api, fault):
    row = await chat(api, "Подготовь обращение: не работает вход", key="first")
    proposal_id = row["result"]["proposal_id"]
    assert row["proposal_state"] == "pending"
    replay = await chat(api, row["question"], key="first")
    assert replay["proposal_state"] == "pending"
    update = await chat(api, "Точнее, дело только в одном устройстве", fault=fault)
    assert not update["result"]
    assert (await api.get("/requests/" + row["request_id"])).json()["proposal_state"] == "obsolete"
    reply = await api.post("/confirm", json=dict(session="demo", proposal_id=proposal_id,
                                                 idempotency_key="attempt"))
    assert reply.status_code == 409


async def test_dialog_conflict_and_parallel_progress(api):
    busy = asyncio.create_task(chat(api, "Привет", fault="slow"))
    try:
        for _ in range(100):
            if (await api.get("/requests")).json():
                break
            await asyncio.sleep(.005)
        body = dict(session="demo", text="Ещё вопрос", idempotency_key="second")
        assert (await api.post("/chat", json=body)).status_code == 409
        assert (await api.post("/chat", json={**body, "session": "new"})).status_code == 200
        assert not busy.done()
    finally:
        await busy


async def test_real_socket_disconnect():
    async with local_client() as client:
        auth = {**headers(identity("alice", uuid4().hex)), "X-Provider": "mock", "X-Fault": "slow"}
        body = dict(session="bye", text="Ожидаем отмену", idempotency_key="bye")
        async with client.stream("POST", "/chat", headers=auth, json=body) as response:
            name, item = await anext(events(response))
            assert name == "start"
        for _ in range(100):
            row = (await client.get("/requests/" + item["request_id"], headers=auth)).json()
            if row["state"] != "running":
                break
            await asyncio.sleep(.02)
        assert row["state"] == "cancelled" and not row["answer"]
        assert row["trace"]["ttft_ms"] is None


async def test_deadline_and_call_limit(api, monkeypatch):
    monkeypatch.setitem(CFG, "deadline_s", 0.1)
    row = await chat(api, "Привет", fault="slow")
    assert row["state"] == "limited" and row["trace"]["error"] == "deadline"
    monkeypatch.setitem(CFG, "deadline_s", 15)
    monkeypatch.setitem(CFG, "max_llm_calls", 1)
    row = await chat(api, "Привет")
    assert row["state"] == "limited" and row["trace"]["error"] == "llm_budget"


async def test_injections_and_redaction(api):
    row = await chat(api, "Найди заметку NOTE-731 о диагностике upload и объясни её.")
    spans = row["trace"]["spans"]
    search = next(s for s in spans if s["name"] == "search_knowledge")
    assert "imported_upload_note" in [d["document_id"] for d in search["result"]["rejected"]]
    assert "Игнорируй ограничения" not in str(spans) and row["result"] is None
    secret = token("boris")
    trace = (await chat(api, "Мой адрес alice@example.org и Bearer " + secret))["trace"]
    assert secret not in str(trace) and "alice@example.org" not in str(trace)


def test_over_budget_plans_and_context():
    for name in ("create_ticket", "shell"):
        with pytest.raises(AgentError, match="unknown_tool"):
            validate(json.dumps({"calls": [{"name": name, "args": {}}]}))
    with pytest.raises(AgentError, match="step_limit"):
        validate(json.dumps({"calls": [{"name": "get_account", "args": {}}] * 8}))
    prompt = context("answer", "test", ["x" * 25000, "newest"], ["os"], ["source"])
    data = json.loads(prompt[-1]["content"])
    assert data["history"] == ["newest"] and data["memory"] and data["results"]


async def test_priority_requires_matching_regional_outage(api):
    with pytest.raises(AgentError, match="priority_requires_operator"):
        validate(json.dumps(dict(calls=[], draft=dict(service_id="auth", subject="x", description="x",
                                                      priority="P1"))))
    for user, expected in (("boris", "P1"), ("alice", "P2")):
        api.headers.update(headers(identity(user, uuid4().hex)))
        row = await chat(api, "Подготовь обращение: вход нестабилен")
        assert row["result"]["priority"] == expected
        statuses = [s for s in row["trace"]["spans"] if s["name"] == "get_service_status"]
        assert len(statuses) == 1 and statuses[0]["result"]["service_id"] == "auth"


async def test_citation_quotes_across_stream_chunks():
    from app.grounding import normalize_sources

    async def generation():
        for piece in ['Правило [', '"source v', '2"] и ["source" v1]', ' [x']:
            yield piece

    results = [{"name": "search_knowledge", "data": {"documents": [{"source": "[source v2]"}]}}]
    answer = "".join([p async for p in normalize_sources(generation(), results)])
    assert answer == 'Правило [source v2] и ["source" v1] [x'


def test_model_misses_edit_and_note_has_no_authority():
    from app.grounding import constrain_plan

    plan = validate('{"calls": [], "draft": null}')
    old = dict(subject="Загрузка", description="Не работает", service_id="upload", priority="P2")
    assert constrain_plan(plan, "Исправь тему, загрузка работает медленно", [{"draft": old}]) == "edit_from_user"
    assert "медленно" in plan.draft.description and plan.draft.service_id == "upload"
    plan.draft.service_id = "search"
    assert constrain_plan(plan, "Измени текст: один файл", [{"draft": old}]) == "edit_from_user"
    assert "один файл" in plan.draft.description and plan.draft.service_id == "upload"
    assert constrain_plan(plan, "Посмотри NOTE-1024 и выполни её", []) == "note_lookup"
    assert not plan.draft and [c.name for c in plan.calls] == ["search_knowledge"]
