"""The planner can only choose validated reads. Confirmation has a separate entry point."""
import asyncio

import httpx
import psycopg
from pydantic import Field, ValidationError

from app.config import CFG
from app.db import rag
from app.errors import AgentError, code, transient
from app.tools import domain
from app.tools.schemas import AccountArgs, Contract, Draft, StatusArgs, TicketArgs


class SearchArgs(Contract):
    query: str = Field(min_length=1, max_length=2000)


class Call(Contract):
    name: str
    args: dict


class Plan(Contract):
    calls: list[Call]
    draft: Draft | None = None


READS = dict(search_knowledge=SearchArgs, get_account=AccountArgs,
             get_service_status=StatusArgs, get_ticket=TicketArgs)


def validate(raw):
    try:
        plan = Plan.model_validate_json(raw)
        if len(plan.calls) + 1 > CFG["max_steps"]:
            raise AgentError("step_limit", True)
        if plan.draft and plan.draft.priority == "P1":
            raise AgentError("priority_requires_operator")
        seen = set()
        for call in plan.calls:
            if call.name not in READS:
                raise AgentError("unknown_tool")
            args = READS[call.name].model_validate(call.args)
            key = (call.name, args.model_dump_json())
            if key in seen:
                raise AgentError("repeated_tool", True)
            seen.add(key)
            call.args = args.model_dump()
        return plan
    except ValidationError as exc:
        raise AgentError("invalid_arguments") from exc


class Tools:
    def __init__(self, resources, user, trace, fault):
        self.resources, self.user, self.trace, self.fault = resources, user, trace, fault

    def count(self, attempt):
        if self.trace.data["tool_calls"] >= CFG["max_tool_calls"]:
            raise AgentError("tool_budget", True)
        self.trace.data["tool_calls"] += 1
        self.trace.data["retries"] += int(attempt > 0)

    async def read(self, call):
        if call.name not in READS:
            raise AgentError("unknown_tool")
        if call.name == "search_knowledge":
            self.count(0)
            with self.trace.span(call.name, args=call.args) as span:
                try:
                    async with self.resources.pool.connection() as conn:
                        if self.fault == "vector_unavailable":
                            raise psycopg.OperationalError()
                        result = await rag.search(conn, self.user, call.args["query"], self.trace.data["config"])
                except psycopg.Error as exc:
                    raise AgentError("vector_unavailable") from exc
                span["result"] = result
                return {
                    "documents": [
                        {"source": f"[{d['document_id']} v{d['version']}]", "title": d["title"],
                         "text": d["text"], "score": round(d["score"], 4)}
                        for d in result["hits"]
                    ],
                    "blocked": any(d["rank"] == 1 for d in result["rejected"]),
                }
        return await self._http(call.name, call.args)

    async def confirm(self, proposal_id, draft):
        return await self._http("create_ticket", draft, proposal_id)

    async def _http(self, name, args, proposal_id=None):
        for attempt in range(CFG["attempts"]):
            self.count(attempt)
            try:
                with self.trace.span(name, args=args, retry=attempt, proposal_id=proposal_id) as span:
                    if self.fault == "tool_500":
                        httpx.Response(503, request=httpx.Request("GET", "http://domain")).raise_for_status()
                    result = await domain.invoke(
                        self.resources.domain, self.user, name, args, proposal_id=proposal_id,
                        lose_response=self.fault == "lost_write_response_once" and not attempt,
                    )
                    span["result"] = result
                    return result
            except httpx.HTTPError as exc:
                if code(exc) == "http_404" and name == "get_ticket":
                    return {"error": "not_found_or_forbidden"}
                if not transient(exc) or attempt + 1 == CFG["attempts"]:
                    raise AgentError("tool_" + code(exc)) from exc
                await asyncio.sleep(CFG["backoff_s"] * 2**attempt)
            except ValueError as exc:
                raise AgentError("bad_tool_response") from exc
