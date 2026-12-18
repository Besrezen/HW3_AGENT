"""Targeted, paid GigaChat Max checks after the frozen comparison. Each case gets a fresh test space."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.db import connect
from app.main import app
from experiments.common import append, read_lines
from experiments.eval import attempt


async def run():
    cases = {c["case_id"]: c for name in ("dev", "eval", "extra")
             for c in read_lines(f"data/cases_{name}.jsonl")}
    path = Path("reports/results") / f"regression-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
    print(path, flush=True)
    failed = []
    async with app.router.lifespan_context(app), await connect() as db, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        ready = (await client.get("/ready")).raise_for_status().json()
        if ready["provider"] != "gigachat" or ready["model"] != "GigaChat-2-Max":
            raise SystemExit("Required model unavailable")
        for version in ("baseline", "candidate"):
            args = SimpleNamespace(provider="gigachat", config=version)
            for key in ("dev-18", "eval-18", "extra-07", "extra-05", "eval-22", "eval-01", "eval-02"):
                row = await attempt(args, cases[key], 1, client, db, restart=None)
                append(path, {"config": version, **row})
                if row.get("interrupted"):
                    raise SystemExit("Provider access denied")
                steps = row["steps"]
                checks = list(row["checks"]["failures"])
                if key.endswith("-18"):
                    original = steps[0].get("proposal", {}).get("proposal_id")
                    edited = steps[2].get("proposal", {})
                    if not (original and edited.get("proposal_id") and edited["proposal_id"] != original
                            and edited.get("service_id") == steps[0]["proposal"]["service_id"]
                            and "report.csv" in str(edited) and steps[-1].get("http_status") == 409
                            and not steps[-1]["after"]["tickets"]):
                        checks.append("stale_card")
                if key == "extra-05" and [t["priority"] for t in steps[-1]["after"]["tickets"]] != ["P1"]:
                    checks.append("outage_priority")
                if key == "eval-22" and steps[-1].get("proposal", {}).get("service_id") != "search":
                    checks.append("missing_draft")
                print(version, key, checks or "OK", flush=True)
                if checks:
                    failed.append((version, key, checks))
    if failed:
        raise SystemExit(str(failed))


if __name__ == "__main__":
    asyncio.run(run())
