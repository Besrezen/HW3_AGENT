"""Only tokens select an identity. A test namespace never changes its permissions."""
import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from fastapi import Header, HTTPException

_USERS = {u["user_id"]: u for u in json.loads(
    Path("data/service_state.json").read_text(encoding="utf-8")
)["identities"]}


@dataclass(frozen=True)
class User:
    user_id: str
    tenant_id: str
    role: str
    space: str = "live"


def identity(user_id: str, space: str = "live") -> User:
    return User(**_USERS[user_id], space=space)


def token(user_id):
    return os.environ.get("TOKEN_" + user_id.upper(), "")


def headers(user: User) -> dict:
    return {"Authorization": "Bearer " + token(user.user_id), "X-Space": user.space}


async def authenticate(authorization: str = Header(""), x_space: str = Header("live")) -> User:
    if x_space != "live" and (
        os.getenv("ENABLE_TEST_SPACES") != "1" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", x_space)
    ):
        raise HTTPException(403, "Тестовое пространство отключено")
    matches = [
        uid for uid in _USERS if token(uid) and secrets.compare_digest(
            authorization.encode(), ("Bearer " + token(uid)).encode()
        )
    ]
    if len(matches) != 1:
        raise HTTPException(401, "Неверный токен")
    return identity(matches[0], x_space)
