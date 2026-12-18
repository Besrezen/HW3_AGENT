"""One bounded HTTP attempt. The caller owns the deadline and retry policy."""

import os

import httpx
from pydantic import TypeAdapter

from app.auth import User, headers
from app.tools.schemas import (
    Account, AccountArgs, Draft, ProposalId, ServiceStatus, StatusArgs, Ticket, TicketArgs,
)


async def invoke(
    client: httpx.AsyncClient,
    user: User,
    name: str,
    args: dict,
    *,
    proposal_id: str | None = None,
    lose_response: bool = False,
) -> dict:
    auth = {**headers(user), "X-Internal-Key": os.environ["INTERNAL_KEY"]}
    if name == "get_account":
        AccountArgs.model_validate(args)
        response = await client.get("/account", headers=auth)
        result = Account
    elif name == "get_service_status":
        status = StatusArgs.model_validate(args)
        response = await client.get(f"/status/{status.service_id}", headers=auth)
        result = ServiceStatus
    elif name == "get_ticket":
        ticket = TicketArgs.model_validate(args)
        response = await client.get(f"/tickets/{ticket.ticket_id}", headers=auth)
        result = Ticket
    elif name == "create_ticket":
        draft = Draft.model_validate(args)
        # A model cannot supply this header via tool arguments.
        auth["Idempotency-Key"] = TypeAdapter(ProposalId).validate_python(proposal_id)
        if lose_response and user.space != "live":
            auth["X-Lose-Response"] = "1"
        response = await client.post("/tickets", headers=auth, json=draft.model_dump())
        result = Ticket
    else:
        raise ValueError("unknown_tool")

    response.raise_for_status()
    data = result.model_validate_json(response.content)
    if isinstance(data, (Account, Ticket)) and data.tenant_id != user.tenant_id:
        raise ValueError("wrong_tenant")
    if isinstance(data, Ticket) and data.user_id != user.user_id:
        if user.role != "operator" or name == "create_ticket":
            raise ValueError("wrong_owner")
    if name == "get_ticket" and data.ticket_id != ticket.ticket_id:
        raise ValueError("wrong_ticket")
    if name == "get_service_status" and data.service_id != status.service_id:
        raise ValueError("wrong_service")
    return data.model_dump()
