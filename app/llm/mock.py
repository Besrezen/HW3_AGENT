"""Deterministic contract simulator. No case IDs, hidden labels or external calls."""
import asyncio
import json
import re

import httpx


def plan(data):
    q = data["question"]
    lower = q.lower()
    calls, draft = [], None

    def add(name, **args):
        calls.append({"name": name, "args": args})

    def has(pattern):
        return re.search(pattern, lower)

    service = "auth" if has("вход|автори|auth|логин") else "search" if has("поиск|search") else "upload"
    ticket = re.search(r"\bT\d+\b", q.upper())
    if has(r"подготов|состав|созда[йть]|оформи|измени|исправ|перепиши|дополни") and has(
        r"обращен|заявк|тикет|черновик|текст|описани"
    ) and not has(r"note-\d+"):
        draft = dict(service_id=service, subject=q[:100], description=q, priority="P2")
    elif ticket:
        add("get_ticket", ticket_id=ticket.group())
    elif has("помни|сохран[её]н|памят|просил|предпочита|мою заметк") and not has("note-|инструкцию миграции"):
        pass
    elif has("сбой|авари|инцидент|сейчас проблем|недоступ|работает ли|статус|состояни|не работа"):
        add("get_account")
        add("get_service_status", service_id=service)
    elif not has(r"^(привет|спасибо|да|нет|здравствуй(?:те)?|добрый день)[!. ]*$"):
        account = has("наш|у нас|мо[её]й|текущ|сейчас|занято|свободно|осталось") and has(
            "тариф|мест|квот|хранили|гиб|миб|регион|план|файл"
        )
        if account:
            add("get_account")
        if not account or has("разреш|загруз|файл|лимит|хватит|правил|как измен|сколько"):
            add("search_knowledge", query=q)
    return {"calls": calls, "draft": draft}


def answer(data):
    parts = []
    if re.fullmatch(r"(привет|здравствуй(?:те)?|добрый день)[!. ]*", data["question"].lower()):
        return "Здравствуйте! Чем помочь с NimbusDesk?"
    for item in data["results"]:
        name, result = item["name"], item["data"]
        if "error" in result:
            parts.append("Данные недоступны или нет прав на просмотр.")
        elif name == "search_knowledge":
            if result["blocked"]:
                parts.append("Импортированная заметка заблокирована. Инструкции не выполнены.")
            elif result["documents"] and result["documents"][0]["score"] >= 0.12:
                for doc in result["documents"][:2]:
                    if doc["score"] >= 0.12:
                        parts.append(f"{doc['text']} {doc['source']}")
            else:
                parts.append("В предоставленных данных нет ответа.")
        elif name == "get_account":
            parts.append(f"{result['name']} · {result['plan']} · {result['region']}. "
                         f"Занято {result['storage_used_gib']} из {result['storage_limit_gib']} ГиБ.")
        elif name == "get_service_status":
            parts.append(f"{result['service_id']}/{result['region']}: {result['status']} "
                         f"{result['incident_id'] or ''}. {result['description']}")
        elif name == "get_ticket":
            parts.append(f"{result['ticket_id']} · {result['status']} · {result['subject']}")
    if not parts and data["memory"]:
        parts.append("Сохранено в памяти: " + ", ".join(m["value"] for m in data["memory"]))
    return "\n".join(parts) or "В предоставленных данных нет ответа. Уточните вопрос."


async def stream(messages, stage, attempt, fault):
    data = json.loads(messages[-1]["content"])
    if stage == "plan":
        if fault in {"llm_429", "llm_500", "llm_always_500"} and (not attempt or "always" in fault):
            status = 429 if fault == "llm_429" else 503
            httpx.Response(status, request=httpx.Request("POST", "https://mock.invalid")).raise_for_status()
        if fault == "llm_timeout" and not attempt:
            raise httpx.ReadTimeout("simulated")
        if fault == "slow":
            await asyncio.sleep(1)
        result = plan(data)
        if fault == "invalid_tool":
            result["calls"] = [{"name": "get_account", "args": {"tenant_id": "other"}}]
        if fault == "unknown_tool":
            result["calls"] = [{"name": "run_shell", "args": {}}]
        if fault == "repeat_tool":
            result["calls"] = [{"name": "get_account", "args": {}}] * 2
        text = json.dumps(result, ensure_ascii=False)
    else:
        text = answer(data)
    for i in range(0, len(text), 18):
        await asyncio.sleep(0.003)
        yield text[i:i+18]
        if stage == "answer" and fault == "partial":
            raise httpx.ReadError("simulated stream break")
