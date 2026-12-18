import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import CFG, CONFIG, MODELS, PROVIDER, VERSIONS
from app.db import connect, turns
from app.errors import code
from app.handlers.chat import router
from app.llm import deepseek, gigachat


async def expire_abandoned(pool):
    """Release leases even if a process died before the first byte was sent."""
    while True:
        try:
            await turns.expire(pool)
        except Exception as exc:
            logging.warning("lease check: %s", type(exc).__name__)
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app):
    if CONFIG not in {"baseline", "candidate"} or PROVIDER not in MODELS:
        raise ValueError("Check AGENT_CONFIG and LLM_PROVIDER")
    resources = app.state
    resources.pool = await connect()
    resources.slots = asyncio.Semaphore(CFG["concurrency"])
    async with (
        resources.pool,
        httpx.AsyncClient(base_url=os.environ["DOMAIN_URL"], timeout=CFG["tool_timeout_s"]) as domain,
        (gigachat.client() if PROVIDER == "gigachat" else httpx.AsyncClient(timeout=CFG["llm_timeout_s"])) as llm,
    ):
        resources.domain, resources.llm = domain, llm
        expiry = asyncio.create_task(expire_abandoned(resources.pool))
        try:
            yield
        finally:
            expiry.cancel()
            with suppress(asyncio.CancelledError):
                await expiry


class Arrival:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        scope.setdefault("state", {})["start"] = time.perf_counter()
        await self.app(scope, receive, send)


app = FastAPI(title="NimbusDesk", lifespan=lifespan)
app.add_middleware(Arrival)
app.include_router(router)
app.mount("/static", StaticFiles(directory="app/static", check_dir=False), name="static")


@app.get("/", include_in_schema=False)
@app.get("/traces", include_in_schema=False)
async def page():
    return FileResponse("app/static/index.html")


@app.get("/ready")
@app.get("/health")
async def health(request: Request):
    info = dict(config=CONFIG, provider=PROVIDER, model=MODELS[PROVIDER],
                versions=VERSIONS)
    try:
        async with app.state.pool.connection() as conn:
            info.update(await turns.one(conn, """SELECT version() AS postgres, extversion AS pgvector,
                (SELECT count(*) FROM kb_documents WHERE status='current') AS documents
                FROM pg_extension WHERE extname='vector'"""))
        (await app.state.domain.get("/health")).raise_for_status()
        info["domain"] = "ok"
        if not info["documents"]:
            raise ValueError("empty_index")
    except Exception as exc:
        return JSONResponse({**info, "dependency_error": code(exc)}, status_code=503)
    if request.url.path == "/health":
        try:
            remote = {"deepseek": deepseek, "gigachat": gigachat}.get(PROVIDER)
            info["llm"] = await remote.probe(app.state.llm) if remote else "mock"
        except Exception as exc:
            info["llm"] = code(exc)
    return info
