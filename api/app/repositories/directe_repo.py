"""Bloc 1 · Renfe en directe i mapa: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc (vegeu db/redis/KEYS.md):
- train:{trip_id}          (Hash): estat en directe d'un tren. L'escriu workers/live.py
- trains:geo               (GEO): posició de cada tren que circula. L'escriu workers/live.py
- canal trains:all         (Pub/Sub): canvis dels trens, per al WebSocket /ws/map
- cache:map:lines:{versió} (String amb TTL): recorreguts de les línies, ja simplificats

- idx:stations             (Redis Search, del bloc 2): les estacions del mapa

Taules de PostgreSQL: routes, trips, shapes, stations, stop_times i calendar (l'horari de Renfe
que carrega el bloc 2).
"""

from dataclasses import dataclass
from datetime import date

from redis.commands.search.query import Query

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis
from app.repositories.trajectes_repo import _SERVICES_SQL, STATION_INDEX

GEO_KEY = "trains:geo"
MAP_CHANNEL = "trains:all"
LINES_CACHE_TTL = 24 * 3600


def train_key(trip_id: str) -> str:
    return f"train:{trip_id}"


# --- Redis: estat dels trens -------------------------------------------------------

async def get_train(trip_id: str) -> dict[str, str]:
    """HGETALL train:{trip_id}. Un diccionari buit si Renfe no en diu res."""
    return await redis.hgetall(train_key(trip_id))


async def get_map_trains() -> list[dict[str, str]]:
    """Els trens del mapa: els membres de trains:geo (ZRANGE) i el Hash de cadascun (HGETALL).

    Tot en dos viatges a Redis, encara que hi hagi 150 trens: els HGETALL van en un pipeline.
    Un membre de trains:geo no caduca mai: si el seu Hash ja ha caducat (Renfe en va deixar de
    parlar fa més de 2 h), se'l treu del mapa (ZREM).
    """
    trip_ids = await redis.zrange(GEO_KEY, 0, -1)
    if not trip_ids:
        return []
    async with redis.pipeline(transaction=False) as pipe:
        for trip_id in trip_ids:
            pipe.hgetall(train_key(trip_id))
        states = await pipe.execute()
    stale = [trip_id for trip_id, state in zip(trip_ids, states, strict=True) if not state]
    if stale:
        await redis.zrem(GEO_KEY, *stale)
    return [{"trip_id": trip_id, **state} for trip_id, state in zip(trip_ids, states, strict=True) if state]


async def get_trip_info(trip_ids: list[str]) -> dict[str, tuple[str | None, str | None, int | None]]:
    """{trip_id: (destinació, color de la línia, hora de sortida en segons)} de l'horari (PostgreSQL).

    Una sola consulta per a tots els trens, per la clau primària de trips (i la de stop_times per
    a la primera parada). No va a Redis perquè no canvia mai durant el dia: és de l'horari.
    """
    if not trip_ids:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT t.trip_id, t.headsign, r.color,
                   (SELECT extract(epoch FROM f.departure_time)::int FROM stop_times f
                     WHERE f.trip_id = t.trip_id ORDER BY f.stop_sequence LIMIT 1)
              FROM trips t
              JOIN routes r ON r.route_id = t.route_id
             WHERE t.trip_id = ANY(%s)
            """,
            (trip_ids,),
        )
        return {trip_id: (headsign, color, first) for trip_id, headsign, color, first in await cur.fetchall()}


# --- Recorreguts de les línies: PostgreSQL amb memòria cau a Redis (cache-aside) ----

async def horari_version() -> str:
    """Els 12 primers caràcters de horari:versio (l'escriu load_gtfs.py del bloc 2)."""
    return ((await redis.get("horari:versio")) or "sense-versio")[:12]


async def get_cached_lines(version: str) -> str | None:
    return await redis.get(f"cache:map:lines:{version}")


async def save_cached_lines(version: str, payload: str) -> None:
    await redis.set(f"cache:map:lines:{version}", payload, ex=LINES_CACHE_TTL)


async def get_line_shapes() -> list[tuple[str, str | None, str | None, str | None, str, float, float]]:
    """(línia, color, color del text, nom, shape_id, lat, lon) de cada punt de cada recorregut, en ordre."""
    async with pool.connection(timeout=5) as conn:
        cur = await conn.execute(
            """
            SELECT r.short_name, max(r.color), max(r.text_color), max(r.long_name), s.shape_id, s.lat, s.lon
              FROM (SELECT DISTINCT route_id, shape_id FROM trips WHERE shape_id IS NOT NULL) t
              JOIN routes r ON r.route_id = t.route_id
              JOIN shapes s ON s.shape_id = t.shape_id
             GROUP BY r.short_name, s.shape_id, s.pt_sequence, s.lat, s.lon
             ORDER BY r.short_name, s.shape_id, s.pt_sequence
            """
        )
        return await cur.fetchall()


# --- Estacions del mapa: Redis Search (idx:stations, el bloc 2 el manté) ----------------

async def map_stations() -> list[tuple[str, str, str, str]]:
    """(stop_id, nom, línies "R11,R2N", loc "lon,lat") de totes les estacions.

    FT.SEARCH idx:stations * LIMIT 0 1000 RETURN 4 stop_id name lines loc: un sol viatge a
    Redis, sense tocar PostgreSQL. Les estacions de prova (demo-*) no surten al mapa.
    """
    q = Query("*").paging(0, 1000).return_fields("stop_id", "name", "lines", "loc")
    result = await redis.ft(STATION_INDEX).search(q)
    stations = []
    for doc in result.docs:
        stop_id, loc = getattr(doc, "stop_id", ""), getattr(doc, "loc", "")
        if loc and stop_id and not stop_id.startswith("demo-"):
            stations.append((stop_id, getattr(doc, "name", ""), getattr(doc, "lines", ""), loc))
    return stations


async def get_station(stop_id: str) -> dict[str, str]:
    """HGETALL station:{stop_id}."""
    return await redis.hgetall(f"station:{stop_id}")


# --- Propers trens d'una estació: PostgreSQL (horari) --------------------------------

@dataclass(frozen=True)
class ArrivalRow:
    trip_id: str
    route: str
    route_color: str | None
    headsign: str | None
    origin: str | None
    first_s: int         # hora de sortida de l'origen (segons des de la mitjanit)
    time_s: int          # hora de pas, en segons des de la mitjanit del dia de servei
    stop_sequence: int
    ends_here: bool


# Trens que passen per l'estació entre dues hores, dels serveis que funcionen aquell dia.
# Fa servir l'índex stop_times_stop_idx (stop_id, departure_time). L'origen (nom i hora de sortida)
# i si acaba aquí es busquen per la clau de stop_times (trip_id, stop_sequence).
_ARRIVALS_SQL = f"""
    WITH services AS ({_SERVICES_SQL})
    SELECT t.trip_id, r.short_name, r.color, t.headsign,
           o.name, o.first_s,
           extract(epoch FROM st.departure_time)::int,
           st.stop_sequence,
           NOT EXISTS (SELECT 1 FROM stop_times n WHERE n.trip_id = t.trip_id AND n.stop_sequence > st.stop_sequence)
      FROM stop_times st
      JOIN trips t  ON t.trip_id = st.trip_id
      JOIN routes r ON r.route_id = t.route_id
      CROSS JOIN LATERAL (
            SELECT s.name, extract(epoch FROM f.departure_time)::int AS first_s
              FROM stop_times f JOIN stations s ON s.stop_id = f.stop_id
             WHERE f.trip_id = t.trip_id
             ORDER BY f.stop_sequence
             LIMIT 1) o
     WHERE st.stop_id = %(stop)s
       AND st.departure_time BETWEEN make_interval(secs => %(from_s)s) AND make_interval(secs => %(to_s)s)
       AND t.service_id IN (SELECT service_id FROM services)
     ORDER BY st.departure_time
     LIMIT 60
"""


async def station_arrivals(stop_id: str, day: date, from_s: int, to_s: int) -> list[ArrivalRow]:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(_ARRIVALS_SQL, {"stop": stop_id, "day": day, "from_s": from_s, "to_s": to_s})
        return [ArrivalRow(*row) for row in await cur.fetchall()]


async def stop_sequences(pairs: list[tuple[str, str]]) -> dict[tuple[str, str], tuple[int, int]]:
    """{(trip_id, stop_id): (stop_sequence, hora en segons)}: on és la propera parada de cada tren
    dins el seu recorregut, i a quina hora hi havia de passar."""
    if not pairs:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT DISTINCT ON (st.trip_id, st.stop_id)
                   st.trip_id, st.stop_id, st.stop_sequence, extract(epoch FROM st.departure_time)::int
              FROM stop_times st
              JOIN unnest(%s::text[], %s::text[]) AS p(trip_id, stop_id)
                ON st.trip_id = p.trip_id AND st.stop_id = p.stop_id
             ORDER BY st.trip_id, st.stop_id, st.stop_sequence
            """,
            ([t for t, _ in pairs], [s for _, s in pairs]),
        )
        return {(trip_id, stop): (seq, time_s) for trip_id, stop, seq, time_s in await cur.fetchall()}


async def live_states(trip_ids: list[str]) -> dict[str, dict[str, str]]:
    """HGETALL train:{trip_id} de cada tren, en un sol pipeline."""
    if not trip_ids:
        return {}
    async with redis.pipeline(transaction=False) as pipe:
        for trip_id in trip_ids:
            pipe.hgetall(train_key(trip_id))
        states = await pipe.execute()
    return {trip_id: state for trip_id, state in zip(trip_ids, states, strict=True) if state}


# --- Trajecte d'un tren: PostgreSQL (horari i traçat) ------------------------------

async def trip_path(trip_id: str) -> tuple[tuple | None, list[tuple], list[tuple[float, float]]]:
    """(capçalera, parades, traçat). Capçalera = (línia, color, destinació); None si no existeix.

    Parades = (stop_id, nom, lat, lon, segons de pas) en ordre. Traçat = punts (lat, lon) de shapes.
    """
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT r.short_name, r.color, t.headsign, t.shape_id
              FROM trips t JOIN routes r ON r.route_id = t.route_id
             WHERE t.trip_id = %s
            """,
            (trip_id,),
        )
        header = await cur.fetchone()
        if header is None:
            return None, [], []
        cur = await conn.execute(
            """
            SELECT st.stop_id, s.name, s.lat, s.lon, extract(epoch FROM st.departure_time)::int
              FROM stop_times st JOIN stations s ON s.stop_id = st.stop_id
             WHERE st.trip_id = %s
             ORDER BY st.stop_sequence
            """,
            (trip_id,),
        )
        stops = await cur.fetchall()
        shape: list[tuple[float, float]] = []
        if header[3]:
            cur = await conn.execute(
                "SELECT lat, lon FROM shapes WHERE shape_id = %s ORDER BY pt_sequence", (header[3],)
            )
            shape = [(lat, lon) for lat, lon in await cur.fetchall()]
    return header[:3], stops, shape
