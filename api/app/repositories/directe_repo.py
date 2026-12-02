"""Bloc 1 · Renfe en directe i mapa: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc (vegeu db/redis/KEYS.md):
- train:{trip_id}          (Hash): estat en directe d'un tren. L'escriu workers/live.py
- trains:geo               (GEO): posició de cada tren que circula. L'escriu workers/live.py
- canal trains:all         (Pub/Sub): canvis dels trens, per al WebSocket /ws/map
- cache:map:lines:{versió} (String amb TTL): recorreguts de les línies, ja simplificats

Taules de PostgreSQL: routes, trips i shapes (l'horari de Renfe que carrega el bloc 2).
"""

from app.repositories.pg_repo import pool
from app.repositories.redis_repo import redis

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


async def get_trip_info(trip_ids: list[str]) -> dict[str, tuple[str | None, str | None]]:
    """{trip_id: (destinació, color de la línia)} de l'horari (PostgreSQL).

    Una sola consulta per a tots els trens, per la clau primària de trips. No va a Redis
    perquè no canvia mai durant el dia: és de l'horari, no del directe.
    """
    if not trip_ids:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT t.trip_id, t.headsign, r.color
              FROM trips t
              JOIN routes r ON r.route_id = t.route_id
             WHERE t.trip_id = ANY(%s)
            """,
            (trip_ids,),
        )
        return {trip_id: (headsign, color) for trip_id, headsign, color in await cur.fetchall()}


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
