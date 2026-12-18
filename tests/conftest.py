import pytest
from app.db import connect


@pytest.fixture
async def db():
    pool = await connect()
    async with pool:
        yield pool
