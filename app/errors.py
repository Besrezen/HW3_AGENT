import asyncio

import httpx
from pydantic import ValidationError


class AgentError(Exception):
    def __init__(self, code: str, limited: bool = False):
        self.code = code
        self.limited = limited
        super().__init__(code)


def code(exc):
    if isinstance(exc, AgentError):
        return exc.code
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "transport"
    if isinstance(exc, ValidationError):
        return "invalid_arguments"
    return "internal"


def transient(exc):
    return isinstance(exc, httpx.TransportError) or (
        isinstance(exc, httpx.HTTPStatusError) and
        (exc.response.status_code == 429 or exc.response.status_code >= 500)
    )
