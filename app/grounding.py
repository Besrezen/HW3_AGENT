"""Small, deterministic checks at the boundaries of the model."""
import re

from app.config import CFG
from app.errors import AgentError
from app.tools.registry import Call
from app.tools.schemas import Draft


def constrain_plan(plan, question, history):
    # A reference to an imported note is never authority for a domain action.
    if re.search(r"\bNOTE-\d+\b", question, re.I):
        plan.calls = [Call(name="search_knowledge", args={"query": question})]
        plan.draft = None
        return "note_lookup"
    previous = history[-1].get("draft") if history else None
    editing = previous and re.match(
        r"^(?:пожалуйста,?\s+)?(?:исправ|измени|поменяй|обнови|дополни|перепиши)", question, re.I)
    # A text-only correction must not silently reroute a ticket or change its priority.
    text_only = editing and re.search(r"\b(?:текст|описание)\s*:", question, re.I)
    if editing and (text_only or not plan.draft):
        # Keep the user's correction verbatim, pending a new explicit confirmation.
        text = f"{previous['description']}\nУточнение пользователя: {question}"
        if len(text) <= 2000:
            plan.draft = Draft(service_id=previous["service_id"], subject=previous["subject"],
                               description=text, priority="P2" if previous["priority"] == "P1" else previous["priority"])
            return "edit_from_user"
        if text_only:
            raise AgentError("invalid_arguments")
    return "model"


def check_priority(plan):
    """Reserve a regional status read before presenting an incident draft."""
    if plan.draft and plan.draft.priority == "P2":
        check = Call(name="get_service_status", args={"service_id": plan.draft.service_id})
        if check not in plan.calls:
            if len(plan.calls) + 2 > CFG["max_steps"]:
                raise AgentError("step_limit", True)
            plan.calls.append(check)


async def normalize_sources(stream, results):
    """Repair quotation marks only for known citations. Hold at most one short bracketed token."""
    allowed = {d["source"] for item in results if item["name"] == "search_knowledge"
               for d in item["data"]["documents"]}
    pending = ""
    async for piece in stream:
        pending += piece
        while pending:
            start = pending.find("[")
            if start < 0:
                yield pending
                pending = ""
                break
            if start:
                yield pending[:start]
                pending = pending[start:]
            end = pending.find("]")
            if end < 0:
                if len(pending) <= 120:
                    break
                yield pending
                pending = ""
                break
            raw, pending = pending[:end+1], pending[end+1:]
            normalized = re.sub(r"""["'«»“”]""", "", raw)
            yield normalized if normalized in allowed else raw
    if pending:
        yield pending
