"""Bloc 4 · Usuaris, reputació i històric: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc: rep:ranking, rep:pending i les Time Series de retards (vegeu
db/redis/KEYS.md). També llegeix train:{trip_id}, trip:{trip_id}:reports i incident:{id}
(dels blocs 1 i 3) per a la previsió de retard.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime

from psycopg import errors
from redis.exceptions import ResponseError

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis

NEW_USER_REPUTATION = 0.5  # RF-23: (0 encerts + 1) / (0 avaluats + 2)


@dataclass(frozen=True)
class UserRow:
    id: int
    username: str
    password_hash: str | None  # None: només entra amb Google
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


# --- Entrar amb Google -------------------------------------------------------------

_google_schema_ready = False


async def _ensure_google_schema() -> None:
    """Afegeix la columna google_sub a les bases de dades creades abans que existís.

    init.sql només s'executa la primera vegada; així ningú no ha d'esborrar el volum.
    """
    global _google_schema_ready
    if _google_schema_ready:
        return
    async with pool.connection(timeout=3) as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub text UNIQUE")
        await conn.execute("ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL")
    _google_schema_ready = True


async def get_user_by_google_sub(google_sub: str) -> UserRow | None:
    await _ensure_google_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE google_sub = %s", (google_sub,))
        row = await cur.fetchone()
    return UserRow(*row) if row else None


async def create_google_user(username: str, google_sub: str) -> UserRow:
    """Llança UsernameTaken si l'àlies ja existeix."""
    await _ensure_google_schema()
    try:
        async with pool.connection(timeout=3) as conn:
            cur = await conn.execute(
                f"INSERT INTO users (username, google_sub) VALUES (%s, %s) RETURNING {_USER_COLUMNS}",
                (username, google_sub),
            )
            row = await cur.fetchone()
    except errors.UniqueViolation as exc:
        raise UsernameTaken(username) from exc
    return UserRow(*row)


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


async def get_all_hourly_max_delays(from_ms: int, to_ms: int, route: str | None = None) -> dict[str, list[tuple[int, float]]]:
    """El mateix que get_hourly_max_delays, però de tots els trens de cop (RF-40).

    TS.MRANGE ... AGGREGATION max 3600000 FILTER kind=delay [route=R11]: llegeix totes
    les sèries que tenen aquestes etiquetes. Retorna {trip_id: [(inici de l'hora en ms, retard màxim)]}.
    """
    filters = ["kind=delay"] + ([f"route={route}"] if route else [])
    rows = await redis.ts().mrange(from_ms, to_ms, filters, aggregation_type="max", bucket_size_msec=HOUR_MS)
    series: dict[str, list[tuple[int, float]]] = {}
    for item in rows:  # [{"ts:delay:<trip>": [etiquetes, [(ts, valor), ...]]}, ...]
        for key, (_labels, samples) in item.items():
            series[key.removeprefix("ts:delay:")] = [(int(ts), float(value)) for ts, value in samples]
    return series


# --- Rànquing de viatgers (RF-29) -------------------------------------------------

async def get_top_reputations(limit: int) -> tuple[list[tuple[int, float]], int]:
    """Els `limit` usuaris amb més reputació (ZREVRANGE ... WITHSCORES) i quants n'hi ha (ZCARD)."""
    async with redis.pipeline(transaction=False) as pipe:
        pipe.zrevrange("rep:ranking", 0, limit - 1, withscores=True)
        pipe.zcard("rep:ranking")
        top, total = await pipe.execute()
    return [(int(member), float(score)) for member, score in top], total


@dataclass(frozen=True)
class UserSummary:
    id: int
    username: str
    role: str
    blocked: bool
    reports: int      # reports que ha fet
    evaluated: int    # reports comprovats
    hits: int         # encerts


_SUMMARY_SQL = """
    SELECT u.id, u.username, u.role, u.blocked,
           (SELECT count(*) FROM reports r WHERE r.user_id = u.id),
           (SELECT count(*) FROM reputation_events e WHERE e.user_id = u.id),
           (SELECT count(*) FILTER (WHERE e.delta > 0) FROM reputation_events e WHERE e.user_id = u.id)
      FROM users u
"""


async def get_user_summaries(user_ids: list[int]) -> dict[int, UserSummary]:
    if not user_ids:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(_SUMMARY_SQL + " WHERE u.id = ANY(%s)", (user_ids,))
        rows = await cur.fetchall()
    return {row[0]: UserSummary(*row) for row in rows}


# --- Rànquing de trens (RF-40) ----------------------------------------------------

@dataclass(frozen=True)
class TripInfo:
    route: str          # "R11"
    departure: str      # "08:05", sortida de la primera parada
    origin: str
    destination: str


async def get_trips_info(trip_ids: list[str]) -> dict[str, TripInfo]:
    if not trip_ids:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT t.trip_id, ro.short_name, to_char(first.departure_time, 'HH24:MI'), s1.name, s2.name
              FROM trips t
              JOIN routes ro ON ro.route_id = t.route_id
              JOIN LATERAL (SELECT stop_id, departure_time FROM stop_times
                             WHERE trip_id = t.trip_id ORDER BY stop_sequence LIMIT 1) first ON true
              JOIN LATERAL (SELECT stop_id FROM stop_times
                             WHERE trip_id = t.trip_id ORDER BY stop_sequence DESC LIMIT 1) last ON true
              JOIN stations s1 ON s1.stop_id = first.stop_id
              JOIN stations s2 ON s2.stop_id = last.stop_id
             WHERE t.trip_id = ANY(%s)
            """,
            (trip_ids,),
        )
        rows = await cur.fetchall()
    return {row[0]: TripInfo(*row[1:]) for row in rows}


# --- Previsió de retard (RF-39) ---------------------------------------------------

@dataclass(frozen=True)
class LiveTrain:
    status: str | None       # programat, en_curs, cancellat, finalitzat
    delay_s: int | None      # retard oficial de Renfe ara mateix


async def get_live_train(trip_id: str) -> LiveTrain:
    status, delay_s = await redis.hmget(f"train:{trip_id}", ["status", "delay_s"])
    return LiveTrain(status, int(delay_s) if delay_s not in (None, "") else None)


@dataclass(frozen=True)
class RecentReport:
    category: str
    observed_delay_min: int | None
    gps_verified: bool
    reputation: float        # reputació de qui l'ha fet


async def get_recent_reports(trip_id: str, since_ms: int) -> list[RecentReport]:
    """Reports d'aquest tren des de `since_ms` (Sorted Set trip:{trip_id}:reports + Hash incident:{id}).

    Es deixen fora els descartats i els eliminats. La reputació de cada autor ve de rep:ranking.
    """
    ids = await redis.zrange(f"trip:{trip_id}:reports", since_ms, "+inf", byscore=True)
    if not ids:
        return []
    async with redis.pipeline(transaction=False) as pipe:
        for report_id in ids:
            pipe.hmget(f"incident:{report_id}", ["category", "observed_delay_min", "gps_verified", "status", "user_id"])
        rows = await pipe.execute()
    rows = [row for row in rows if row[0] and row[3] not in ("descartat", "eliminat")]
    if not rows:
        return []
    scores = await redis.zmscore("rep:ranking", [row[4] for row in rows])
    return [
        RecentReport(
            category=category,
            observed_delay_min=int(observed) if observed not in (None, "") else None,
            gps_verified=gps == "1",
            reputation=float(score) if score is not None else NEW_USER_REPUTATION,
        )
        for (category, observed, gps, _status, _user), score in zip(rows, scores)
    ]


# --- Moderació (RF-41) ------------------------------------------------------------

@dataclass(frozen=True)
class ModerationReport:
    id: int
    trip_id: str
    user_id: int
    username: str
    category: str
    observed_delay_min: int | None
    comment: str | None
    status: str
    created_at: datetime
    confirmations: int
    denials: int


async def list_reports(limit: int, include_removed: bool = False) -> list[ModerationReport]:
    """Els reports més nous amb el seu autor i els vots, per moderar-los."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT r.id, r.trip_id, u.id, u.username, r.category, r.observed_delay_min, r.comment,
                   r.status, r.created_at,
                   count(v.*) FILTER (WHERE v.vote = 1),
                   count(v.*) FILTER (WHERE v.vote = -1)
              FROM reports r
              JOIN users u ON u.id = r.user_id
              LEFT JOIN report_votes v ON v.report_id = r.id
             WHERE %(all)s OR r.status <> 'eliminat'
             GROUP BY r.id, u.id
             ORDER BY r.created_at DESC
             LIMIT %(limit)s
            """,
            {"all": include_removed, "limit": limit},
        )
        rows = await cur.fetchall()
    return [ModerationReport(*row) for row in rows]


async def remove_report(report_id: int) -> str | None:
    """Marca el report com a eliminat (PostgreSQL i Redis). Retorna el trip_id, o None si no existeix.

    No s'esborra la fila: així queda constància de què s'ha moderat.
    """
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "UPDATE reports SET status = 'eliminat' WHERE id = %s RETURNING trip_id", (report_id,)
        )
        row = await cur.fetchone()
    if row is None:
        return None
    trip_id = row[0]
    key = f"incident:{report_id}"
    if await redis.exists(key):  # si ja ha caducat de Redis, no es torna a crear
        await redis.hset(key, "status", "eliminat")
    await redis.zrem("rep:pending", str(report_id))  # el worker de reputació ja no l'ha de comprovar
    confirmations, denials = await redis.hmget(key, ["confirmations", "denials"])
    await redis.publish(
        f"trip:{trip_id}",
        json.dumps({
            "type": "vots",
            "report_id": report_id,
            "confirmations": int(confirmations or 0),
            "denials": int(denials or 0),
            "status": "eliminat",
        }),
    )
    return trip_id


async def search_users(query: str, limit: int) -> list[UserSummary]:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            _SUMMARY_SQL + " WHERE u.username ILIKE %s ORDER BY lower(u.username) LIMIT %s",
            (f"%{query}%", limit),
        )
        rows = await cur.fetchall()
    return [UserSummary(*row) for row in rows]


async def set_blocked(user_id: int, blocked: bool) -> UserRow | None:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            f"UPDATE users SET blocked = %s WHERE id = %s RETURNING {_USER_COLUMNS}", (blocked, user_id)
        )
        row = await cur.fetchone()
    return UserRow(*row) if row else None


async def remove_from_ranking(user_id: int) -> None:
    await redis.zrem("rep:ranking", str(user_id))
