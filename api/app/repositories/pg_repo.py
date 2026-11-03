"""Connexions a PostgreSQL compartides per tota l'API (psycopg, SQL a mà, sense ORM).

Les consultes de cada bloc van al seu fitxer (directe_repo.py, trajectes_repo.py,
reports_repo.py, usuaris_repo.py). L'esquema de les taules és a db/postgres/init.sql.
"""

from psycopg_pool import AsyncConnectionPool

from app.config import settings

# Grup de connexions reutilitzables; s'obre en arrencar l'API (vegeu main.py)
pool = AsyncConnectionPool(settings.database_url, min_size=1, max_size=10, open=False)


async def open_pool() -> None:
    await pool.open()


async def close_pool() -> None:
    await pool.close()


async def ping() -> bool:
    async with pool.connection(timeout=3) as conn:
        await conn.execute("SELECT 1")
    return True
