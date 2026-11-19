"""Bloc 4 · Usuaris, reputació i històric: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc: rep:ranking i les Time Series de retards (vegeu db/redis/KEYS.md).
"""

from dataclasses import dataclass
from datetime import date

from psycopg import errors
from redis.exceptions import ResponseError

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


async def get_reputation(user_id: int) -> float | None:
    score = await redis.zscore("rep:ranking", str(user_id))
    return float(score) if score is not None else None


async def set_reputation(user_id: int, reputation: float) -> None:
    await redis.zadd("rep:ranking", {str(user_id): reputation})


async def get_rank(user_id: int) -> tuple[int, int] | None:
    """Posició de l'usuari al rànquing de reputació (1 = el millor) i total d'usuaris."""
    async with redis.pipeline(transaction=False) as pipe:
        pipe.zrevrank("rep:ranking", str(user_id))  # ZREVRANK: posició de més a menys reputació
        pipe.zcard("rep:ranking")                   # ZCARD: quants n'hi ha
        rank, total = await pipe.execute()
    return None if rank is None else (rank + 1, total)


# --- PostgreSQL: dades del perfil (RF-23, RF-28) ----------------------------------

@dataclass(frozen=True)
class ProfileStats:
    reports: int       # reports que ha fet
    gps_verified: int  # dels quals, fets des del tren (GPS)
    evaluated: int     # reports ja comprovats (un moviment de reputació per report)
    hits: int          # comprovats que eren certs
    main_route: str | None  # línia on viatja més (cartera + reports)


async def get_profile_stats(user_id: int) -> ProfileStats:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT
                (SELECT count(*) FROM reports WHERE user_id = %(u)s),
                (SELECT count(*) FILTER (WHERE gps_verified) FROM reports WHERE user_id = %(u)s),
                (SELECT count(*) FROM reputation_events WHERE user_id = %(u)s),
                (SELECT count(*) FILTER (WHERE delta > 0) FROM reputation_events WHERE user_id = %(u)s),
                (SELECT ro.short_name
                   FROM (SELECT trip_id FROM tickets WHERE user_id = %(u)s
                         UNION ALL
                         SELECT trip_id FROM reports WHERE user_id = %(u)s) AS v
                   JOIN trips t ON t.trip_id = v.trip_id
                   JOIN routes ro ON ro.route_id = t.route_id
                  GROUP BY ro.short_name
                  ORDER BY count(*) DESC, ro.short_name
                  LIMIT 1)
            """,
            {"u": user_id},
        )
        row = await cur.fetchone()
    return ProfileStats(*row)


@dataclass(frozen=True)
class Movement:
    delta: int
    reason: str
    day: date                 # dia del tren (o del moviment, si no va lligat a cap report)
    route: str | None         # "R11"
    departure: str | None     # "08:05": hora de sortida del tren


async def get_movements(user_id: int, limit: int = 5) -> list[Movement]:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT e.delta,
                   e.reason,
                   COALESCE(r.service_date, (e.created_at AT TIME ZONE 'Europe/Madrid')::date),
                   ro.short_name,
                   to_char(st.departure_time, 'HH24:MI')
              FROM reputation_events e
              LEFT JOIN reports r     ON r.id = e.report_id
              LEFT JOIN trips t       ON t.trip_id = r.trip_id
              LEFT JOIN routes ro     ON ro.route_id = t.route_id
              LEFT JOIN stop_times st ON st.trip_id = t.trip_id AND st.stop_sequence = 1
             WHERE e.user_id = %s
             ORDER BY e.created_at DESC
             LIMIT %s
            """,
            (user_id, limit),
        )
        rows = await cur.fetchall()
    return [Movement(*row) for row in rows]


# --- Redis Time Series: històric de retards (RF-37, RF-38) ------------------------

HOUR_MS = 3600 * 1000


async def get_hourly_max_delays(trip_id: str, from_ms: int, to_ms: int) -> list[tuple[int, float]]:
    """Retard màxim (en segons) de cada hora, amb TS.RANGE ... AGGREGATION max 3600000.

    Es demana per hores (i no per dies) perquè les hores coincideixen amb les d'aquí
    tant a l'hivern com a l'estiu; el servei les agrupa per dia.
    Retorna [(inici de l'hora en ms, retard màxim)]; buit si el tren no té històric.
    """
    try:
        rows = await redis.ts().range(
            f"ts:delay:{trip_id}", from_ms, to_ms, aggregation_type="max", bucket_size_msec=HOUR_MS
        )
    except ResponseError:  # la sèrie no existeix
        return []
    return [(int(ts), float(value)) for ts, value in rows]
