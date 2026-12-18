"""NimbusDesk HTTP API. The agent has no direct access to these tables."""

import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response

from app.auth import User, authenticate
from app.db import connect
from app.tools.schemas import Account, Draft, ProposalId, ServiceId, ServiceStatus, Ticket, TicketId

HERE = Path(__file__).resolve().parent
TICKET_FIELDS = "ticket_id, user_id, tenant_id, service_id, subject, description, priority, status"


async def seed(conn):
    """Reconcile the read-only fixtures, preserving all submitted tickets."""
    data = json.loads((HERE.parent / "data/service_state.json").read_text(encoding="utf-8"))
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('domain:seed'))")
        await conn.execute((HERE / "schema.sql").read_text(encoding="utf-8"))
        for item in data["accounts"]:
            await conn.execute(
                """INSERT INTO domain.accounts
                   VALUES (%(tenant_id)s, %(name)s, %(plan)s, %(region)s,
                           %(storage_used_gib)s, %(storage_limit_gib)s)
                   ON CONFLICT (tenant_id) DO UPDATE SET
                     name=EXCLUDED.name, plan=EXCLUDED.plan, region=EXCLUDED.region,
                     storage_used_gib=EXCLUDED.storage_used_gib,
                     storage_limit_gib=EXCLUDED.storage_limit_gib""",
                Account.model_validate(item).model_dump(),
            )
        for item in data["service_statuses"]:
            await conn.execute(
                """INSERT INTO domain.statuses
                   VALUES (%(service_id)s, %(region)s, %(status)s, %(incident_id)s, %(description)s)
                   ON CONFLICT (service_id, region) DO UPDATE SET
                     status=EXCLUDED.status, incident_id=EXCLUDED.incident_id,
                     description=EXCLUDED.description""",
                ServiceStatus.model_validate(item).model_dump(),
            )
        for item in data["tickets"]:
            await conn.execute(
                f"""INSERT INTO domain.tickets ({TICKET_FIELDS})
                    VALUES (%(ticket_id)s, %(user_id)s, %(tenant_id)s, %(service_id)s,
                            %(subject)s, %(description)s, %(priority)s, %(status)s)
                    ON CONFLICT (ticket_id) DO UPDATE SET
                      user_id=EXCLUDED.user_id, tenant_id=EXCLUDED.tenant_id,
                      service_id=EXCLUDED.service_id, subject=EXCLUDED.subject,
                      description=EXCLUDED.description, priority=EXCLUDED.priority,
                      status=EXCLUDED.status
                    WHERE tickets.space IS NULL""",
                Ticket.model_validate(item).model_dump(),
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await connect()
    try:
        async with pool.connection() as conn:
            await seed(conn)
        app.state.pool = pool
        yield
    finally:
        await pool.close()


async def internal(x_internal_key: Annotated[str, Header()] = ""):
    key = os.environ["INTERNAL_KEY"]
    if not key or not secrets.compare_digest(key.encode(), x_internal_key.encode()):
        raise HTTPException(403, "internal_only")


app = FastAPI(title="NimbusDesk domain API", lifespan=lifespan)
api = APIRouter(dependencies=[Depends(internal)])
Actor = Annotated[User, Depends(authenticate)]


async def fetch(request: Request, sql: str, params: tuple):
    async with request.app.state.pool.connection() as conn:
        row = await (await conn.execute(sql, params)).fetchone()
    if row is None:
        raise HTTPException(404, "not_found")
    return row


@app.get("/health")
async def health(request: Request):
    await fetch(request, "SELECT 1 FROM domain.accounts LIMIT 1", ())
    return {"ok": True}


@api.get("/account", response_model=Account)
async def account(request: Request, user: Actor):
    return await fetch(request, "SELECT * FROM domain.accounts WHERE tenant_id=%s", (user.tenant_id,))


@api.get("/status/{service_id}", response_model=ServiceStatus)
async def status(request: Request, user: Actor, service_id: ServiceId):
    return await fetch(
        request,
        """SELECT s.* FROM domain.statuses s JOIN domain.accounts a ON a.region=s.region
           WHERE a.tenant_id=%s AND s.service_id=%s""",
        (user.tenant_id, service_id),
    )


@api.get("/tickets/{ticket_id}", response_model=Ticket)
async def ticket(request: Request, user: Actor, ticket_id: TicketId):
    return await fetch(
        request,
        f"""SELECT {TICKET_FIELDS} FROM domain.tickets
            WHERE ticket_id=%s AND tenant_id=%s AND (space IS NULL OR space=%s)
              AND (user_id=%s OR %s)""",
        (ticket_id, user.tenant_id, user.space, user.user_id, user.role == "operator"),
    )


class LostWriteResponse(Response):
    """Intentionally unfinished ASGI response: Uvicorn closes the socket."""

    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})


@api.post("/tickets", response_model=Ticket)
async def create_ticket(
    request: Request,
    user: Actor,
    draft: Draft,
    proposal_id: Annotated[ProposalId, Header(alias="Idempotency-Key")],
    x_lose_response: Annotated[str, Header()] = "",
):
    values = draft.model_dump()
    key = (user.space, user.user_id, proposal_id)
    async with request.app.state.pool.connection() as conn, conn.transaction():
        created = await conn.execute(
            """INSERT INTO domain.tickets
                 (space, user_id, proposal_id, tenant_id, service_id, subject, description, priority)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (space, user_id, proposal_id) DO NOTHING""",
            (*key, user.tenant_id, draft.service_id, draft.subject, draft.description, draft.priority),
        )
        # A concurrent insert may have won. READ COMMITTED now sees its committed result.
        cursor = await conn.execute(
            f"""SELECT {TICKET_FIELDS} FROM domain.tickets
                WHERE space=%s AND user_id=%s AND proposal_id=%s AND tenant_id=%s""",
            (*key, user.tenant_id),
        )
        row = await cursor.fetchone()
        if not row or any(row[field] != value for field, value in values.items()):
            raise HTTPException(409, "proposal_content_conflict")

    # Never interrupt an in-flight transaction. A replay skips this branch.
    if (
        created.rowcount == 1
        and user.space != "live"
        and os.getenv("ENABLE_TEST_SPACES") == "1"
        and x_lose_response == "1"
    ):
        return LostWriteResponse()
    return row


app.include_router(api)


async def main():
    async with lifespan(app):
        print("NimbusDesk domain seed OK")


if __name__ == "__main__":
    asyncio.run(main())
