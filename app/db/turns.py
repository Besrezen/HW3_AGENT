"""PostgreSQL owns request state, conversation ordering and proposal contents."""
import hashlib
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from app.config import CFG
from app.db import rag

FIELDS = """request_id,question,session,answer,state,config,created_at,result,
    (SELECT p.state FROM proposals p WHERE p.proposal_id=requests.result->>'proposal_id'
     AND p.space=requests.space AND p.owner=requests.owner) AS proposal_state"""


async def one(conn, sql, params=()):
    return await (await conn.execute(sql, params)).fetchone()


async def begin(pool, user, body, config, kind):
    owner = (user.space, user.user_id)
    scope = (*owner, body.session)
    fingerprint = hashlib.sha256((kind + body.model_dump_json()).encode()).hexdigest()
    rid = uuid4().hex
    async with pool.connection() as conn:
        await conn.execute("INSERT INTO sessions VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", scope)
        await conn.execute("INSERT INTO profiles(space,owner) VALUES (%s,%s) ON CONFLICT DO NOTHING", owner)
        inserted = await one(conn,
            """INSERT INTO requests(space,owner,session,request_id,idem,fingerprint,kind,config,question,state,revision)
               SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,'running',revision
               FROM profiles WHERE space=%s AND owner=%s
               ON CONFLICT DO NOTHING RETURNING request_id""",
            (*scope, rid, body.idempotency_key, fingerprint, kind, config,
             body.text if kind == "chat" else "Подтверждение " + body.proposal_id, *owner))
        if inserted:
            if kind == "chat":
                # Revoke the prior card before invoking a fallible planner. An edit
                # can arrive as free text, fail validation, time out or be cancelled.
                await conn.execute(
                    """UPDATE proposals SET state='obsolete' WHERE space=%s AND owner=%s
                       AND session=%s AND state='pending'""", scope)
            return rid, None
        row = await one(conn,
            """SELECT request_id,fingerprint,state,answer,result,trace->>'error' AS error FROM requests
               WHERE space=%s AND owner=%s AND idem=%s""",
            (*owner, body.idempotency_key))
        if not row or row["state"] == "running":
            raise HTTPException(409, "dialog_busy")
        if row.pop("fingerprint") != fingerprint:
            raise HTTPException(409, "idempotency_conflict")
        return row["request_id"], row


async def expire(pool):
    async with pool.connection() as conn:
        await conn.execute(
            """UPDATE requests SET state='failed', trace=trace || '{"error":"expired","state":"failed"}'
               WHERE state='running' AND created_at < now() - make_interval(secs => %s)""",
            (CFG["deadline_s"] + 15,))


async def history(conn, user, session):
    rows = await conn.execute(
        """SELECT question,answer,result - 'proposal_id' AS draft FROM requests JOIN profiles USING(space,owner,revision)
           WHERE space=%s AND owner=%s AND session=%s AND state='completed' AND kind='chat'
           ORDER BY created_at DESC LIMIT %s""",
        (user.space, user.user_id, session, CFG["history_pairs"]))
    return list(reversed(await rows.fetchall()))


async def change_memory(pool, user, key, value=None):
    async with pool.connection() as conn:
        fact = await (rag.forget(conn, user, key) if value is None
                      else rag.remember(conn, user, key, value))
        if fact is None:
            raise HTTPException(404, "memory_not_found")
        await conn.execute(
            """INSERT INTO profiles VALUES (%s,%s,1) ON CONFLICT(space,owner)
               DO UPDATE SET revision=profiles.revision+1""", (user.space, user.user_id))
        return fact


async def claim(pool, user, session, proposal_id):
    async with pool.connection() as conn:
        return await one(conn,
            """UPDATE proposals SET state=CASE WHEN state='sent' THEN state ELSE 'sending' END
               WHERE space=%s AND owner=%s AND session=%s AND proposal_id=%s AND state<>'obsolete'
               RETURNING draft,ticket""", (user.space, user.user_id, session, proposal_id))


async def finish(pool, trace, state, error, answer="", result=None, confirmed=None):
    rid = trace.data["request_id"]
    async with pool.connection() as conn:
        with trace.span("commit"):
            row = await one(conn,
                """UPDATE requests SET state=%s,answer=%s,result=%s
                   WHERE request_id=%s AND state='running' RETURNING space,owner,session""",
                (state, answer, Jsonb(result) if result else None, rid))
            if not row:
                return
            scope = (row["space"], row["owner"], row["session"])
            if result and state == "completed":
                if confirmed:
                    await conn.execute(
                        "UPDATE proposals SET state='sent',ticket=%s WHERE proposal_id=%s",
                        (Jsonb(result), confirmed))
                else:
                    draft = {k: v for k, v in result.items() if k != "proposal_id"}
                    await conn.execute(
                        """INSERT INTO proposals(proposal_id,space,owner,session,draft,state)
                           VALUES (%s,%s,%s,%s,%s,'pending')""",
                        (result["proposal_id"], *scope, Jsonb(draft)))
        await conn.execute("UPDATE requests SET trace=%s WHERE request_id=%s",
                           (Jsonb(trace.finish(state, error)), rid))


async def read(pool, user, rid=None):
    async with pool.connection() as conn:
        owner = (user.space, user.user_id)
        if rid:
            row = await one(conn,
                f"SELECT {FIELDS},trace FROM requests WHERE space=%s AND owner=%s AND request_id=%s",
                (*owner, rid))
            if not row:
                raise HTTPException(404, "request_not_found")
            return row
        return await (await conn.execute(
            f"""SELECT {FIELDS} FROM requests WHERE space=%s AND owner=%s
                ORDER BY created_at DESC LIMIT 60""", owner)).fetchall()
