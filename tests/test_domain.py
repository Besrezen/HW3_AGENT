"""Use the real private HTTP service and a fresh namespace in each test."""

import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.auth import headers, identity
from app.tools.domain import invoke
from domain.main import seed

DRAFT = {
    "service_id": "upload",
    "subject": "Сбой при загрузке",
    "description": "Получаю ошибку при отправке файла",
    "priority": "P2",
}


@pytest.fixture
def space():
    return "domain_" + uuid4().hex


@pytest.fixture
async def api():
    async with httpx.AsyncClient(base_url=os.environ["DOMAIN_URL"], timeout=8) as client:
        yield client


async def test_auth_and_owner_scope(api, space):
    alice = identity("alice", space)
    olga = identity("olga", space)
    boris = identity("boris", space)
    # Even a valid end-user token does not allow direct domain writes.
    resp = await api.post("/tickets", headers={**headers(alice), "Idempotency-Key": "x"}, json=DRAFT)
    assert resp.status_code == 403
    internal = {"X-Internal-Key": os.environ["INTERNAL_KEY"]}
    assert (await api.get("/account", headers=internal)).status_code == 401
    assert (await invoke(api, alice, "get_account", {}))["plan"] == "Team"
    assert (await invoke(api, boris, "get_account", {}))["plan"] == "Business"
    for user, region in [(alice, "eu"), (boris, "us")]:
        data = await invoke(api, user, "get_service_status", {"service_id": "upload"})
        assert data["region"] == region
    assert (await invoke(api, alice, "get_ticket", {"ticket_id": "T100"}))["user_id"] == "alice"
    assert (await invoke(api, olga, "get_ticket", {"ticket_id": "T101"}))["user_id"] == "anton"
    for user, ticket_id in [(alice, "T101"), (olga, "T200"), (alice, "T99999999")]:
        with pytest.raises(httpx.HTTPStatusError) as err:
            await invoke(api, user, "get_ticket", {"ticket_id": ticket_id})
        assert err.value.response.status_code == 404
        assert err.value.response.json() == {"detail": "not_found"}


async def test_invalid_args_never_reach_http(space):
    def forbidden(request):
        pytest.fail("A bad tool argument reached the HTTP transport")

    alice = identity("alice", space)
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden), base_url="http://test") as api:
        for name, args in [
            ("get_account", {"tenant_id": "borealis"}),
            ("get_service_status", {"service_id": "upload", "region": "us"}),
            ("get_service_status", {"service_id": "https://example.com"}),
            ("get_ticket", {"ticket_id": "T200/../../account"}),
            ("create_ticket", {**DRAFT, "user_id": "boris"}),
            ("create_ticket", {**DRAFT, "priority": "P0"}),
            ("create_ticket", {**DRAFT, "description": " "}),
        ]:
            with pytest.raises(ValidationError):
                await invoke(api, alice, name, args, proposal_id="test")
        with pytest.raises(ValidationError):
            await invoke(api, alice, "create_ticket", DRAFT)
        with pytest.raises(ValueError, match="unknown_tool"):
            await invoke(api, alice, "run_shell", {})


async def test_lost_reply_is_after_commit_and_replay_is_safe(api, space, db):
    alice = identity("alice", space)
    with pytest.raises(httpx.RemoteProtocolError):
        await invoke(api, alice, "create_ticket", DRAFT, proposal_id="lost", lose_response=True)

    async with db.connection() as conn:
        cursor = await conn.execute("SELECT ticket_id FROM domain.tickets WHERE space=%s", (space,))
        committed = await cursor.fetchall()
    assert len(committed) == 1
    replay = await invoke(api, alice, "create_ticket", DRAFT, proposal_id="lost", lose_response=True)
    assert replay["ticket_id"] == committed[0]["ticket_id"]
    with pytest.raises(httpx.HTTPStatusError) as err:
        await invoke(api, alice, "create_ticket", {**DRAFT, "subject": "другое"}, proposal_id="lost")
    assert err.value.response.status_code == 409
    with pytest.raises(httpx.HTTPStatusError) as err:
        await invoke(api, identity("alice", space + "_2"), "get_ticket", committed[0])
    assert err.value.response.status_code == 404


async def test_concurrent_replays_and_seed(api, space, db):
    alice = identity("alice", space)
    replies = await asyncio.gather(*[
        invoke(api, alice, "create_ticket", DRAFT, proposal_id="parallel") for _ in range(5)
    ])
    assert all(reply == replies[0] for reply in replies)
    async with db.connection() as conn, conn.transaction(force_rollback=True):
        await seed(conn)
        await seed(conn)
        cursor = await conn.execute("SELECT ticket_id FROM domain.tickets WHERE space=%s", (space,))
        assert await cursor.fetchall() == [{"ticket_id": replies[0]["ticket_id"]}]
