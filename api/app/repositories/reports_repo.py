"""Bloc 3 · Reports i temps real: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc (vegeu db/redis/KEYS.md):
- trip:{trip_id}:riders    (Set + TTL 6 h)
- ratelimit:{user_id}      (String, INCR + EXPIRE 10 min)
- incident:{report_id}     (Hash + TTL 6 h)
- trip:{trip_id}:reports   (Sorted Set + TTL 6 h)
- stream:reports           (Stream, MAXLEN ~ 100000)
- canal Pub/Sub trip:{trip_id}

Taules de PostgreSQL (vegeu db/postgres/init.sql):
- checkins, reports, report_votes, trips, routes, stop_times, stations
"""

import json
from datetime import date, datetime, timedelta, timezone

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis

REPORT_TTL = 6 * 3600    # 6 h (RD-06, RF-21)
RATELIMIT_TTL = 600      # 10 min (RD-08, RF-22)
STREAM_MAXLEN = 100_000  # RD-13


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Check-in (RF-16) --------------------------------------------------------


async def add_checkin(user_id: int, trip_id: str, service_date: date) -> tuple[bool, int]:
    """Guarda el check-in a PostgreSQL i afegeix l'usuari al Set trip:{trip_id}:riders."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            INSERT INTO checkins (user_id, trip_id, service_date)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id, trip_id, service_date) DO NOTHING
            RETURNING id
            """,
            (user_id, trip_id, service_date),
        )
        already = (await cur.fetchone()) is None
        await conn.commit()

    key = f"trip:{trip_id}:riders"
    pipe = redis.pipeline()
    pipe.sadd(key, str(user_id))
    pipe.expire(key, REPORT_TTL)
    pipe.scard(key)
    _, _, riders = await pipe.execute()
    return already, int(riders)


async def riders_info(trip_id: str, user_id: int) -> tuple[int, bool]:
    """Retorna (nombre de viatgers a bord, si l'usuari ja ha fet check-in)."""
    key = f"trip:{trip_id}:riders"
    pipe = redis.pipeline()
    pipe.scard(key)
    pipe.sismember(key, str(user_id))
    riders, is_member = await pipe.execute()
    return int(riders), bool(is_member)


# --- Antispam (RF-22, RD-08) -------------------------------------------------


async def check_rate_limit(user_id: int, max_reports: int) -> bool:
    """INCR + EXPIRE a ratelimit:{user_id}. Retorna True si pot enviar un report."""
    key = f"ratelimit:{user_id}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, RATELIMIT_TTL)
    return int(count) <= max_reports


# --- Reports (RF-18, RF-19, RF-21, RD-06) ------------------------------------


async def create_report(
    *,
    user_id: int,
    alias: str,
    trip_id: str,
    service_date: date,
    category: str,
    observed_delay_min: int | None,
    comment: str | None,
    gps_verified: bool = False,
) -> dict[str, str]:
    """Desa el report a PostgreSQL i a Redis (Hash, Sorted Set i Stream)."""
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=REPORT_TTL)
    created_iso = _iso(now)

    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            INSERT INTO reports (
                user_id, trip_id, service_date, category,
                observed_delay_min, comment, gps_verified, status,
                created_at, expires_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'per_confirmar', %s, %s)
            RETURNING id
            """,
            (
                user_id,
                trip_id,
                service_date,
                category,
                observed_delay_min,
                comment,
                gps_verified,
                now,
                expires_at,
            ),
        )
        row = await cur.fetchone()
        await conn.commit()

    report_id = int(row[0])
    gps_flag = "1" if gps_verified else "0"

    incident: dict[str, str] = {
        "report_id": str(report_id),
        "trip_id": trip_id,
        "user_id": str(user_id),
        "alias": alias,
        "category": category,
        "gps_verified": gps_flag,
        "status": "per_confirmar",
        "confirmations": "0",
        "denials": "0",
        "created_at": created_iso,
    }
    if observed_delay_min is not None:
        incident["observed_delay_min"] = str(observed_delay_min)
    if comment is not None:
        incident["comment"] = comment

    stream_event: dict[str, str] = {
        "report_id": str(report_id),
        "trip_id": trip_id,
        "user_id": str(user_id),
        "category": category,
        "gps_verified": gps_flag,
        "ts": created_iso,
    }
    if observed_delay_min is not None:
        stream_event["observed_delay_min"] = str(observed_delay_min)

    zset_key = f"trip:{trip_id}:reports"
    incident_key = f"incident:{report_id}"
    score_ms = int(now.timestamp() * 1000)

    pipe = redis.pipeline()
    pipe.hset(incident_key, mapping=incident)
    pipe.expire(incident_key, REPORT_TTL)
    pipe.zadd(zset_key, {str(report_id): score_ms})
    pipe.expire(zset_key, REPORT_TTL)
    pipe.xadd("stream:reports", stream_event, maxlen=STREAM_MAXLEN, approximate=True)
    await pipe.execute()

    return incident


async def list_trip_reports(trip_id: str, user_id: int) -> tuple[list[dict[str, str]], dict[int, int]]:
    report_ids = await redis.zrange(f"trip:{trip_id}:reports", 0, -1, desc=True)
    if not report_ids:
        return [], {}

    pipe = redis.pipeline()
    for rid in report_ids:
        pipe.hgetall(f"incident:{rid}")
    raw_items: list[dict[str, str]] = await pipe.execute()

    incidents = [item for item in raw_items if item and item.get("status") not in ("eliminat", "descartat")]
    if not incidents:
        return [], {}

    ids_int = [int(item["report_id"]) for item in incidents]
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "SELECT report_id, vote FROM report_votes WHERE user_id = %s AND report_id = ANY(%s)",
            (user_id, ids_int),
        )
        rows = await cur.fetchall()
    my_votes = {int(rid): int(vote) for rid, vote in rows}
    return incidents, my_votes

# --- Vots (RF-20) ------------------------------------------------------------


async def get_report_meta(report_id: int) -> tuple[str, int, str] | None:
    """Retorna (trip_id, owner_user_id, status) d'un report, o None si no existeix."""
    incident = await redis.hgetall(f"incident:{report_id}")
    if incident:
        return incident["trip_id"], int(incident["user_id"]), incident.get("status", "per_confirmar")

    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "SELECT trip_id, user_id, status FROM reports WHERE id = %s",
            (report_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return str(row[0]), int(row[1]), str(row[2])


async def upsert_vote(report_id: int, user_id: int, vote: int) -> tuple[int, int, str]:
    """Desa o canvia el vot a PostgreSQL i actualitza els comptadors a Redis."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "SELECT vote FROM report_votes WHERE report_id = %s AND user_id = %s",
            (report_id, user_id),
        )
        prev = await cur.fetchone()
        prev_vote = int(prev[0]) if prev else None

        await conn.execute(
            """
            INSERT INTO report_votes (report_id, user_id, vote)
            VALUES (%s, %s, %s)
            ON CONFLICT (report_id, user_id)
            DO UPDATE SET vote = EXCLUDED.vote
            """,
            (report_id, user_id, vote),
        )
        cur = await conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE vote = 1),
                COUNT(*) FILTER (WHERE vote = -1)
            FROM report_votes
            WHERE report_id = %s
            """,
            (report_id,),
        )
        counts = await cur.fetchone()
        cur = await conn.execute("SELECT status FROM reports WHERE id = %s", (report_id,))
        status_row = await cur.fetchone()
        await conn.commit()

    confirmations = int(counts[0])
    denials = int(counts[1])
    pg_status = str(status_row[0]) if status_row else "per_confirmar"

    key = f"incident:{report_id}"
    if await redis.exists(key):
        pipe = redis.pipeline()
        if prev_vote != vote:
            if vote == 1:
                pipe.hincrby(key, "confirmations", 1)
                if prev_vote == -1:
                    pipe.hincrby(key, "denials", -1)
            else:
                pipe.hincrby(key, "denials", 1)
                if prev_vote == 1:
                    pipe.hincrby(key, "confirmations", -1)
        pipe.hget(key, "status")
        results = await pipe.execute()
        redis_status = results[-1]
        status = str(redis_status) if redis_status else pg_status
    else:
        status = pg_status

    return confirmations, denials, status


# --- Parades i estat del tren (RF-12) ----------------------------------------


async def get_trip_stops(trip_id: str) -> tuple[tuple[str, str | None] | None, list[tuple[int, str, str, int]]]:
    """Llegeix la capçalera del tren i les seves parades ordenades de PostgreSQL."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT r.short_name, t.headsign
            FROM trips t
            JOIN routes r ON r.route_id = t.route_id
            WHERE t.trip_id = %s
            """,
            (trip_id,),
        )
        header = await cur.fetchone()
        if header is None:
            return None, []

        cur = await conn.execute(
            """
            SELECT
                st.stop_sequence,
                st.stop_id,
                s.name,
                EXTRACT(EPOCH FROM st.departure_time)::int AS dep_s
            FROM stop_times st
            JOIN stations s ON s.stop_id = st.stop_id
            WHERE st.trip_id = %s
            ORDER BY st.stop_sequence
            """,
            (trip_id,),
        )
        stops = [(int(r[0]), str(r[1]), str(r[2]), int(r[3])) for r in await cur.fetchall()]
    return (str(header[0]), header[1]), stops


async def get_train_live(trip_id: str) -> dict[str, str]:
    """Llegeix el Hash train:{trip_id} (escrit pel bloc 1 o per seed_demo.py)."""
    return await redis.hgetall(f"train:{trip_id}")


# --- Pub/Sub (RD-05, RF-34, RNF-02) ------------------------------------------


def trip_channel(trip_id: str) -> str:
    return f"trip:{trip_id}"


async def publish_trip_event(trip_id: str, event: dict) -> None:
    """Publica un event JSON al canal Pub/Sub del tren."""
    await redis.publish(trip_channel(trip_id), json.dumps(event))
