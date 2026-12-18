"""One trace per attempt. Persist an allow-listed record, never HTTP headers."""
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from app.config import CFG, MODELS, VERSIONS
from app.errors import code

_SECRETS = [v for k, v in os.environ.items() if v and (
    k.startswith("TOKEN_") or k in {"DEEPSEEK_API_KEY", "GIGACHAT_CREDENTIALS", "INTERNAL_KEY", "DATABASE_URL", "DB_PASSWORD"}
)]
_SENSITIVE = re.compile(
    r"(?i)\b(?:bearer\s+|sk-|(?:пароль|password|token|токен|cvv|api[_ -]?key)\s*[:=]\s*)[\w./+=:-]+"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<![\d.])(?:\d[ -]?){13,19}(?!\d)"
)


def redact(value):
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        for secret in _SECRETS:
            value = value.replace(secret, "[secret]")
        return _SENSITIVE.sub("[redacted]", value)
    return value


class Trace:
    def __init__(self, rid, config, provider, start):
        self.start = start
        self.data = dict(
            request_id=rid, config=config, provider=provider, versions=VERSIONS,
            model=MODELS[provider],
            timestamp=datetime.now(timezone.utc).isoformat(),
            state="running", error=None, duration_ms=None, ttft_ms=None,
            llm_calls=0, tool_calls=0, input_tokens=0, output_tokens=0,
            retries=0, cost_usd=None, spans=[],
        )
        self.reserved_output = 0
        self.input_bytes = 0

    def ms(self):
        return round((time.perf_counter() - self.start) * 1000, 3)

    @contextmanager
    def span(self, name, **kwargs):
        span = dict(name=name, start_ms=self.ms(), status="ok", **kwargs)
        self.data["spans"].append(span)
        try:
            yield span
        except BaseException as exc:
            span.update(status="error", error=code(exc))
            raise
        finally:
            span["duration_ms"] = round(self.ms() - span["start_ms"], 3)

    def finish(self, state, error):
        calls = [s for s in self.data["spans"] if s["name"] == "llm"]
        cost = None
        if calls and all(s.get("cost_usd") is not None for s in calls):
            cost = round(sum(s["cost_usd"] for s in calls), 10)
        if self.data["provider"] == "gigachat":
            complete = all("billed_tokens" in s for s in calls)
            self.data["cost_rub"] = round(sum(s["cost_rub"] for s in calls), 8) if complete else None
            self.data["billed_tokens"] = sum(s["billed_tokens"] for s in calls) if complete else None
        self.data.update(
            state=state, error=error, duration_ms=self.ms(), cost_usd=cost,
            input_tokens=sum(s.get("input_tokens", 0) for s in calls),
            output_tokens=sum(s.get("output_tokens", 0) for s in calls),
            provider_ms=round(sum(s["duration_ms"] for s in calls), 3),
            budget={"reserved_output": self.reserved_output, "input_bytes": self.input_bytes,
                    "deadline_s": CFG["deadline_s"]},
        )
        return redact(self.data)
