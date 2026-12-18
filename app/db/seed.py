import asyncio
from pathlib import Path

from app.db import connect, rag


async def seed():
    pool = await connect()
    async with pool, pool.connection() as conn:
        for path in ("app/db/schema.sql", "app/db/rag.sql"):
            await conn.execute(Path(path).read_text(encoding="utf-8"))
        await rag.seed(conn)
        print("Индекс документов обновлён")


if __name__ == "__main__":
    asyncio.run(seed())
