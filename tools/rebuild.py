import asyncio
from app.db import connect, rag


async def main():
    pool = await connect()
    async with pool, pool.connection() as conn:
        await rag.rebuild(conn)
        print("Индекс памяти восстановлен")


if __name__ == "__main__":
    asyncio.run(main())
