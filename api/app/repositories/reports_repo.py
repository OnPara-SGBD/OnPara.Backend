# Consultes a Redis i PostgreSQL per check-ins, reports, vots i parades

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis

REPORT_TTL = 6 * 3600
RATELIMIT_TTL = 600
STREAM_MAXLEN = 100_000
GPS_RADIUS_M = 200


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def is_near_train(trip_id: str, lat: float, lon: float, radius_m: int = GPS_RADIUS_M) -> bool:
    nearby = await redis.geosearch(
        "trains:geo",
        longitude=lon,
        latitude=lat,
        radius=radius_m,
        unit="m",
    )
    return trip_id in nearby


async def add_checkin(
    user_id: int,
    trip_id: str,
    service_date: date,
    gps_verified: bool = False,
) -> tuple[bool, int, bool]:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            INSERT INTO checkins (user_id, trip_id, service_date, gps_verified)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id, trip_id, service_date)
            DO UPDATE SET gps_verified = checkins.gps_verified OR EXCLUDED.gps_verified
            RETURNING (xmax = 0) AS inserted, gps_verified
            """,
            (user_id, trip_id, service_date, gps_verified),
        )
        row = await cur.fetchone()
        await conn.commit()

    already = not bool(row[0])
    saved_gps = bool(row[1])

    key = f"trip:{trip_id}:riders"
    pipe = redis.pipeline()
    pipe.sadd(key, str(user_id))
    pipe.expire(key, REPORT_TTL)
    pipe.scard(key)
    _, _, riders = await pipe.execute()
    return already, int(riders), saved_gps


async def has_verified_checkin(user_id: int, trip_id: str, service_date: date) -> bool:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT gps_verified
            FROM checkins
            WHERE user_id = %s AND trip_id = %s AND service_date = %s
            """,
            (user_id, trip_id, service_date),
        )
        row = await cur.fetchone()
    return bool(row[0]) if row else False


async def riders_info(trip_id: str, user_id: int) -> tuple[int, bool]:
    key = f"trip:{trip_id}:riders"
    pipe = redis.pipeline(transaction=False)
    pipe.scard(key)
    pipe.sismember(key, str(user_id))
    riders, is_member = await pipe.execute()
    return int(riders), bool(is_member)


async def check_rate_limit(user_id: int, max_reports: int) -> bool:
    key = f"ratelimit:{user_id}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, RATELIMIT_TTL)
    return int(count) <= max_reports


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

    pipe = redis.pipeline(transaction=False)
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


async def get_report_meta(report_id: int) -> tuple[str, int, str] | None:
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


async def get_trip_stops(trip_id: str) -> tuple[tuple[str, str | None] | None, list[tuple[int, str, str, int]]]:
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
    return await redis.hgetall(f"train:{trip_id}")


# --- Es pot pujar a aquest tren ara? (check-in i reports) ---------------------------

@dataclass(frozen=True)
class TripSchedule:
    first_departure_s: int   # sortida de la primera parada, en segons des de mitjanit (pot passar de 24 h)
    last_arrival_s: int      # arribada a l'última parada
    runs_today: bool         # el calendari de Renfe diu que circula avui
    runs_yesterday: bool     # ...o ahir (els trens de després de mitjanit són del servei d'ahir)


# Si un servei circula un dia: el calendari setmanal d'aquell dia, més els dies afegits
# (calendar_dates tipus 1) i menys els suprimits (tipus 2). La mateixa regla que el bloc 2.
_RUNS_ON = """
    ((EXISTS (SELECT 1 FROM calendar_dates cd
               WHERE cd.service_id = t.service_id AND cd.date = %(DAY)s AND cd.exception_type = 1)
      OR EXISTS (SELECT 1 FROM calendar c
                  WHERE c.service_id = t.service_id AND %(DAY)s BETWEEN c.start_date AND c.end_date
                    AND CASE extract(isodow FROM %(DAY)s::date)
                          WHEN 1 THEN c.monday WHEN 2 THEN c.tuesday WHEN 3 THEN c.wednesday
                          WHEN 4 THEN c.thursday WHEN 5 THEN c.friday WHEN 6 THEN c.saturday
                          ELSE c.sunday END))
     AND NOT EXISTS (SELECT 1 FROM calendar_dates cd
                      WHERE cd.service_id = t.service_id AND cd.date = %(DAY)s AND cd.exception_type = 2))
"""


async def get_trip_schedule(trip_id: str, today: date) -> TripSchedule | None:
    """Quan surt i arriba el tren i si circula avui o ahir. None si no és a l'horari."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            f"""
            SELECT EXTRACT(EPOCH FROM min(st.departure_time))::int,
                   EXTRACT(EPOCH FROM max(st.arrival_time))::int,
                   {_RUNS_ON.replace("DAY", "today")},
                   {_RUNS_ON.replace("DAY", "yesterday")}
              FROM trips t
              JOIN stop_times st ON st.trip_id = t.trip_id
             WHERE t.trip_id = %(trip)s
             GROUP BY t.service_id
            """,
            {"trip": trip_id, "today": today, "yesterday": today - timedelta(days=1)},
        )
        row = await cur.fetchone()
    return TripSchedule(int(row[0]), int(row[1]), bool(row[2]), bool(row[3])) if row else None


async def get_boarding_info(
    trip_id: str, today: date, live: dict[str, str] | None = None
) -> tuple[TripSchedule | None, dict[str, str]]:
    """L'horari del tren (PostgreSQL) i el seu estat en directe (Redis, si no el tenim ja)."""
    schedule = await get_trip_schedule(trip_id, today)
    return schedule, live if live is not None else await get_train_live(trip_id)


def trip_channel(trip_id: str) -> str:
    return f"trip:{trip_id}"


async def publish_trip_event(trip_id: str, event: dict) -> None:
    await redis.publish(trip_channel(trip_id), json.dumps(event))
