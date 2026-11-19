"""Bloc 2 · Horaris, trajectes i cartera: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc (vegeu db/redis/KEYS.md):
- station:{stop_id} i l'índex idx:stations (Redis Search): cerca d'estacions (RF-04)
- user:{user_id}:searches (Sorted Set): trajectes consultats sense guardar (RF-10)
- train:{trip_id} (Hash, l'escriu el bloc 1): només es llegeix, per al retard en directe

Taules de PostgreSQL: stations, routes, trips, stop_times, calendar, calendar_dates
(l'horari de Renfe, el carrega ingest/load_gtfs.py) i tickets (la cartera).
"""

import time
from dataclasses import dataclass
from datetime import date

from redis.commands.search.field import GeoField, TagField, TextField
from redis.commands.search.index_definition import IndexDefinition, IndexType
from redis.commands.search.query import Query
from redis.exceptions import ResponseError

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis

STATION_PREFIX = "station:"
STATION_INDEX = "idx:stations"
SEARCHES_KEEP = 5               # trajectes consultats que es recorden per usuari
SEARCHES_TTL = 30 * 24 * 3600   # i durant quant de temps (30 dies sense consultar res)


# --- Redis Search: estacions (RF-04) -------------------------------------------------

async def ensure_station_index() -> None:
    """FT.CREATE idx:stations, igual que ingest/load_gtfs.py (vegeu KEYS.md).

    Normalment l'índex el crea load_gtfs.py; això és per si l'API arrenca abans.
    """
    try:
        await redis.ft(STATION_INDEX).info()
    except ResponseError:
        await redis.ft(STATION_INDEX).create_index(
            [
                TextField("search", no_stem=True),
                TextField("name", no_stem=True, weight=2.0),
                TagField("lines"),
                GeoField("loc"),
            ],
            definition=IndexDefinition(prefix=[STATION_PREFIX], index_type=IndexType.HASH),
            stopwords=[],
        )


async def search_stations(query: str, limit: int) -> list[dict[str, str]]:
    """FT.SEARCH idx:stations <query> LIMIT 0 <limit> DIALECT 2."""
    q = Query(query).paging(0, limit).return_fields("stop_id", "name", "lines").dialect(2)
    try:
        result = await redis.ft(STATION_INDEX).search(q)
    except ResponseError as exc:
        if "no such index" not in str(exc).lower():
            raise
        await ensure_station_index()
        result = await redis.ft(STATION_INDEX).search(q)
    return [
        {"stop_id": doc.stop_id, "name": doc.name, "lines": getattr(doc, "lines", "")}
        for doc in result.docs
    ]


async def get_station_names(stop_ids: list[str]) -> dict[str, str]:
    if not stop_ids:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute("SELECT stop_id, name FROM stations WHERE stop_id = ANY(%s)", (stop_ids,))
        rows = await cur.fetchall()
    return {stop_id: name for stop_id, name in rows}


# --- PostgreSQL: trens que fan un trajecte (RF-05) ------------------------------------

@dataclass(frozen=True)
class TripRow:
    trip_id: str
    service_date: date
    route: str
    route_color: str | None
    headsign: str | None
    departure_s: int   # segons des de la mitjanit del dia de servei (pot passar de 24 h)
    arrival_s: int


# Serveis que funcionen un dia concret: els del calendari setmanal d'aquell dia,
# més els afegits a calendar_dates (1) i menys els suprimits (2).
_SERVICES_SQL = """
    SELECT service_id FROM calendar
     WHERE %(day)s BETWEEN start_date AND end_date
       AND CASE extract(isodow FROM %(day)s::date)
             WHEN 1 THEN monday WHEN 2 THEN tuesday WHEN 3 THEN wednesday
             WHEN 4 THEN thursday WHEN 5 THEN friday WHEN 6 THEN saturday
             ELSE sunday END
    UNION
    SELECT service_id FROM calendar_dates WHERE date = %(day)s AND exception_type = 1
    EXCEPT
    SELECT service_id FROM calendar_dates WHERE date = %(day)s AND exception_type = 2
"""

# Trens que passen per l'origen i, més endavant (stop_sequence més gran), per la destinació.
# Fa servir els índexs stop_times_stop_idx (stop_id, departure_time) i la clau de stop_times.
_TRIPS_SQL = f"""
    WITH services AS ({_SERVICES_SQL})
    SELECT t.trip_id,
           %(day)s::date,
           r.short_name,
           r.color,
           t.headsign,
           extract(epoch FROM a.departure_time)::int,
           extract(epoch FROM b.arrival_time)::int
      FROM stop_times a
      JOIN stop_times b ON b.trip_id = a.trip_id AND b.stop_sequence > a.stop_sequence
      JOIN trips t      ON t.trip_id = a.trip_id
      JOIN routes r     ON r.route_id = t.route_id
     WHERE a.stop_id = %(origin)s
       AND b.stop_id = %(destination)s
       AND a.departure_time >= make_interval(secs => %(after)s)
       AND t.service_id IN (SELECT service_id FROM services)
     ORDER BY a.departure_time
     LIMIT %(limit)s
"""


async def find_trips(origin: str, destination: str, day: date, after_s: int, limit: int) -> list[TripRow]:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            _TRIPS_SQL,
            {"origin": origin, "destination": destination, "day": day, "after": after_s, "limit": limit},
        )
        rows = await cur.fetchall()
    return [TripRow(*row) for row in rows]


# --- Redis: estat en directe dels trens (train:{trip_id}, bloc 1) ---------------------

async def live_states(trip_ids: list[str]) -> dict[str, dict[str, str]]:
    """Un HGETALL per tren, tots en un sol viatge a Redis (pipeline)."""
    if not trip_ids:
        return {}
    async with redis.pipeline(transaction=False) as pipe:
        for trip_id in trip_ids:
            pipe.hgetall(f"train:{trip_id}")
        states = await pipe.execute()
    return {trip_id: state for trip_id, state in zip(trip_ids, states) if state}


# --- Redis: trajectes consultats (user:{user_id}:searches, Sorted Set) ----------------

def _searches_key(user_id: int) -> str:
    return f"user:{user_id}:searches"


async def add_recent_search(user_id: int, origin: str, destination: str) -> None:
    """ZADD amb l'hora com a puntuació; es queden només els SEARCHES_KEEP més nous."""
    key = _searches_key(user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.zadd(key, {f"{origin}>{destination}": int(time.time() * 1000)})
        pipe.zremrangebyrank(key, 0, -(SEARCHES_KEEP + 1))
        pipe.expire(key, SEARCHES_TTL)
        await pipe.execute()


async def get_recent_searches(user_id: int) -> list[tuple[str, str]]:
    """Del més recent al més antic: [(origen, destinació), ...]."""
    members = await redis.zrange(_searches_key(user_id), 0, -1, desc=True)
    return [tuple(m.split(">", 1)) for m in members if ">" in m]
