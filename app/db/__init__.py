import os

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


async def connect() -> AsyncConnectionPool:
    pool = AsyncConnectionPool(
        os.environ["DATABASE_URL"], min_size=1, max_size=20, timeout=5,
        kwargs={"row_factory": dict_row, "options": "-c statement_timeout=6000"},
        open=False,
    )
    await pool.open(wait=True, timeout=15)
    return pool
