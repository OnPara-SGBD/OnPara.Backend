"""Bloc 4 · Usuaris, reputació i històric: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc: rep:ranking i les Time Series de retards (vegeu db/redis/KEYS.md).
"""

from dataclasses import dataclass

from psycopg import errors

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis

NEW_USER_REPUTATION = 0.5  # RF-23: (0 encerts + 1) / (0 avaluats + 2)


@dataclass(frozen=True)
class UserRow:
    id: int
    username: str
    password_hash: str
    role: str
    blocked: bool


class UsernameTaken(Exception):
    """Ja hi ha un usuari amb aquest nom (sense distingir majúscules)."""


_USER_COLUMNS = "id, username, password_hash, role, blocked"


# --- PostgreSQL: taula users ---------------------------------------------------

async def create_user(username: str, password_hash: str) -> UserRow:
    try:
        async with pool.connection(timeout=3) as conn:
            cur = await conn.execute(
                f"INSERT INTO users (username, password_hash) VALUES (%s, %s) RETURNING {_USER_COLUMNS}",
                (username, password_hash),
            )
            row = await cur.fetchone()
    except errors.UniqueViolation as exc:
        raise UsernameTaken(username) from exc
    return UserRow(*row)


async def get_user_by_username(username: str) -> UserRow | None:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE lower(username) = lower(%s)",
            (username,),
        )
        row = await cur.fetchone()
    return UserRow(*row) if row else None


async def get_user_by_id(user_id: int) -> UserRow | None:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE id = %s", (user_id,))
        row = await cur.fetchone()
    return UserRow(*row) if row else None


async def update_password_hash(user_id: int, password_hash: str) -> None:
    async with pool.connection(timeout=3) as conn:
        await conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))


# --- Redis: rep:ranking (Sorted Set, membre = user_id, puntuació = reputació) ----

async def init_reputation(user_id: int) -> None:
    # NX: només si encara no hi és, per no trepitjar una reputació que ja existeixi
    await redis.zadd("rep:ranking", {str(user_id): NEW_USER_REPUTATION}, nx=True)
