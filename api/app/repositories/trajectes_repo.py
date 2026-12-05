"""Bloc 2 · Horaris, trajectes i cartera: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc (vegeu db/redis/KEYS.md):
- station:{stop_id} i l'índex idx:stations (Redis Search): cerca d'estacions (RF-04)
- user:{user_id}:searches (Sorted Set): trajectes consultats sense guardar (RF-10)
- stations:popular (Sorted Set): quantes vegades s'ha buscat cada estació (RF-04)
- cache:trips:{versió}:{origen}:{destí}:{dia} (String amb TTL): memòria cau dels trens d'un dia
- reminders:due (Sorted Set): avisos programats, puntuació = quan s'ha d'avisar (RF-07)
- avisos:{user_id} (List): els últims avisos enviats a l'usuari (els escriu ingest/workers/reminders.py)
- user:{user_id}:habituals:{dia} (String amb TTL): avui ja s'han posat a la cartera els trens dels habituals
- user:{user_id}:scans (String amb TTL): quants bitllets ha escanejat l'última hora (límit de l'OCR)
- user:{user_id}:counted:{origen}>{destí} (String amb TTL): per comptar cada cerca un sol cop
- train:{trip_id} (Hash, l'escriu el bloc 1): només es llegeix, per al retard en directe

Taules de PostgreSQL: stations, routes, trips, stop_times, calendar, calendar_dates
(l'horari de Renfe, el carrega ingest/load_gtfs.py) i tickets (la cartera).
"""

import json
import statistics
import time
from contextvars import ContextVar
from dataclasses import astuple, dataclass
from datetime import date, time as clock

from psycopg import errors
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
POPULAR_KEY = "stations:popular"
COUNTED_TTL = 6 * 3600          # la mateixa cerca del mateix usuari compta un cop cada 6 h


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


async def near_stations(lat: float, lon: float, km: float, limit: int) -> list[dict[str, str]]:
    """Estacions a menys de km quilòmetres, de la més propera a la més llunyana.

    FT.AGGREGATE idx:stations "@loc:[lon lat km km]" LOAD 3 @stop_id @name @lines
        APPLY "geodistance(@loc, lon, lat)" AS dist SORTBY 2 @dist ASC LIMIT 0 limit
    El filtre @loc fa servir el camp GEO de l'índex; geodistance dona els metres fins a cadascuna.
    """
    await ensure_station_index()
    raw = await redis.execute_command(
        "FT.AGGREGATE", STATION_INDEX, f"@loc:[{lon} {lat} {km} km]",
        "LOAD", "4", "@stop_id", "@name", "@lines", "@loc",
        "APPLY", f"geodistance(@loc, {lon}, {lat})", "AS", "dist",
        "SORTBY", "2", "@dist", "ASC",
        "LIMIT", "0", str(limit),
    )
    # Amb RESP3 (el client de l'API) arriba un diccionari; amb RESP2, una llista [total, [camp, valor...], ...]
    if isinstance(raw, dict):
        items = [r.get("extra_attributes", {}) for r in raw.get("results", [])]
    else:
        items = [dict(zip(item[::2], item[1::2], strict=True)) for item in raw[1:]]
    return [{k: fields.get(k, "") for k in ("stop_id", "name", "lines", "dist")} for fields in items]


async def count_search(user_id: int, origin: str, destination: str) -> None:
    """Suma un punt a l'origen i a la destinació a stations:popular (ZINCRBY).

    La pantalla torna a demanar els trens cada 30 s: SET NX amb TTL fa que la mateixa cerca
    del mateix usuari només compti una vegada cada 6 hores.
    """
    if await redis.set(f"user:{user_id}:counted:{origin}>{destination}", 1, nx=True, ex=COUNTED_TTL):
        async with redis.pipeline(transaction=True) as pipe:
            pipe.zincrby(POPULAR_KEY, 1, origin)
            pipe.zincrby(POPULAR_KEY, 1, destination)
            await pipe.execute()


async def popular_stations(limit: int) -> list[dict[str, str]]:
    """Les estacions més buscades: ZREVRANGE stations:popular i el nom de cadascuna (HMGET), en un pipeline."""
    ranked = await redis.zrevrange(POPULAR_KEY, 0, limit - 1, withscores=True)
    if not ranked:
        return []
    async with redis.pipeline(transaction=False) as pipe:
        for stop_id, _ in ranked:
            pipe.hmget(f"{STATION_PREFIX}{stop_id}", "name", "lines")
        details = await pipe.execute()
    return [
        {"stop_id": stop_id, "name": name, "lines": lines or "", "searches": str(int(score))}
        for (stop_id, score), (name, lines) in zip(ranked, details, strict=True)
        if name  # una estació que ja no és a l'horari
    ]


async def count_scan(user_id: int, window_s: int) -> int:
    """INCR user:{id}:scans i, si és el primer de la finestra, EXPIRE: quants n'ha fet aquesta hora."""
    key = f"user:{user_id}:scans"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window_s, nx=True)  # NX: el compte enrere comença amb el primer, no es renova
        count, _ = await pipe.execute()
    return int(count)


async def get_station_names(stop_ids: list[str]) -> dict[str, str]:
    if not stop_ids:
        return {}
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute("SELECT stop_id, name FROM stations WHERE stop_id = ANY(%s)", (stop_ids,))
        rows = await cur.fetchall()
    return {stop_id: name for stop_id, name in rows}


async def all_stations() -> list[tuple[str, str]]:
    """Totes les estacions de l'horari de Renfe (sense les de prova), per reconèixer-les en un bitllet (RF-08)."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute("SELECT stop_id, name FROM stations WHERE stop_id NOT LIKE 'demo-%' ORDER BY name")
        return [(stop_id, name) for stop_id, name in await cur.fetchall()]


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


# Trajectes amb un transbord (RF-05): origen -> X amb un tren, X -> destinació amb un altre.
# leg1: els trens que surten de l'origen a partir de l'hora i les parades per on passen després.
# leg2: els trens que arriben a la destinació i les parades per on passen abans.
# Es creuen per l'estació X, amb temps per canviar d'andana (min_change) i sense esperar massa
# (max_wait). Per a cada primer tren es queda la combinació que arriba abans (DISTINCT ON).
_TRANSFERS_SQL = f"""
    WITH services AS ({_SERVICES_SQL}),
    leg1 AS (
        SELECT a.trip_id, a.departure_time AS dep, b.stop_id AS x, b.arrival_time AS arr_x
          FROM stop_times a
          JOIN stop_times b ON b.trip_id = a.trip_id AND b.stop_sequence > a.stop_sequence
          JOIN trips t      ON t.trip_id = a.trip_id
         WHERE a.stop_id = %(origin)s
           AND a.departure_time >= make_interval(secs => %(after)s)
           AND b.stop_id NOT IN (%(origin)s, %(destination)s)
           AND t.service_id IN (SELECT service_id FROM services)
    ),
    leg2 AS (
        SELECT c.trip_id, c.stop_id AS x, c.departure_time AS dep_x, d.arrival_time AS arr
          FROM stop_times c
          JOIN stop_times d ON d.trip_id = c.trip_id AND d.stop_sequence > c.stop_sequence
          JOIN trips t      ON t.trip_id = c.trip_id
         WHERE d.stop_id = %(destination)s
           AND c.stop_id NOT IN (%(origin)s, %(destination)s)
           AND t.service_id IN (SELECT service_id FROM services)
    ),
    best AS (
        SELECT DISTINCT ON (l1.trip_id)
               l1.trip_id AS t1, l1.dep, l1.x, l1.arr_x, l2.trip_id AS t2, l2.dep_x, l2.arr
          FROM leg1 l1
          JOIN leg2 l2 ON l2.x = l1.x
                      AND l2.trip_id <> l1.trip_id
                      AND l2.dep_x >= l1.arr_x + make_interval(secs => %(min_change)s)
                      AND l2.dep_x <= l1.arr_x + make_interval(secs => %(max_wait)s)
         ORDER BY l1.trip_id, l2.arr, l2.dep_x DESC
    )
    SELECT best.t1, r1.short_name, r1.color, t1.headsign,
           extract(epoch FROM best.dep)::int, extract(epoch FROM best.arr_x)::int,
           best.x, sx.name,
           best.t2, r2.short_name, r2.color, t2.headsign,
           extract(epoch FROM best.dep_x)::int, extract(epoch FROM best.arr)::int
      FROM best
      JOIN trips t1    ON t1.trip_id = best.t1
      JOIN routes r1   ON r1.route_id = t1.route_id
      JOIN trips t2    ON t2.trip_id = best.t2
      JOIN routes r2   ON r2.route_id = t2.route_id
      JOIN stations sx ON sx.stop_id = best.x
     ORDER BY best.arr, best.dep DESC
     LIMIT %(limit)s
"""


@dataclass(frozen=True)
class TransferRow:
    leg1: TripRow       # de l'origen a l'estació de transbord
    station_id: str
    station_name: str
    leg2: TripRow       # de l'estació de transbord a la destinació


async def find_transfers(
    origin: str, destination: str, day: date, after_s: int, min_change_s: int, max_wait_s: int, limit: int
) -> list[TransferRow]:
    async with pool.connection(timeout=5) as conn:
        cur = await conn.execute(
            _TRANSFERS_SQL,
            {"origin": origin, "destination": destination, "day": day, "after": after_s,
             "min_change": min_change_s, "max_wait": max_wait_s, "limit": limit},
        )
        rows = await cur.fetchall()
    return [
        TransferRow(
            leg1=TripRow(t1, day, route1, color1, head1, dep1, arr_x),
            station_id=x,
            station_name=x_name,
            leg2=TripRow(t2, day, route2, color2, head2, dep_x, arr2),
        )
        for t1, route1, color1, head1, dep1, arr_x, x, x_name, t2, route2, color2, head2, dep_x, arr2 in rows
    ]


DAY_LIMIT = 2000  # tots els trens d'un dia entre dues estacions (a Rodalies no n'hi ha ni 200)


async def day_trips_pg(origin: str, destination: str, day: date) -> list[TripRow]:
    """Tots els trens d'un dia entre dues estacions, de PostgreSQL (la font de veritat)."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            _TRIPS_SQL,
            {"origin": origin, "destination": destination, "day": day, "after": 0, "limit": DAY_LIMIT},
        )
        rows = await cur.fetchall()
    return [TripRow(*row) for row in rows]


# --- Redis: memòria cau de l'horari (cache-aside) --------------------------------------
#
# La consulta de dalt fa un JOIN de stop_times amb ella mateixa (400.000 files) i el calendari.
# L'horari d'un dia no canvia, així que el resultat es guarda a Redis i les següents vegades
# (qualsevol hora del dia, qualsevol usuari) es llegeix d'allà. El retard en directe no es
# guarda mai aquí: es llegeix cada vegada de train:{trip_id}.
# La clau porta la versió de l'horari (horari:versio, la posa load_gtfs.py): quan Renfe en
# publica un de nou, les claus canvien soles i les velles caduquen pel seu TTL.

CACHE_TTL = 6 * 3600
VERSION_KEY = "horari:versio"
VERSION_REFRESH_S = 60
_version: dict[str, object] = {"value": "", "read_at": 0.0}
# D'on ha sortit l'horari en aquesta petició i quant ha tardat: el router ho posa a les capçaleres
horari_timing: ContextVar[list[tuple[str, float]] | None] = ContextVar("horari_timing", default=None)


async def horari_version() -> str:
    """La versió de l'horari (els 12 primers caràcters del SHA-256), recordada 60 s a memòria."""
    if time.monotonic() - float(_version["read_at"]) > VERSION_REFRESH_S:  # type: ignore[arg-type]
        _version["value"] = ((await redis.get(VERSION_KEY)) or "sense-versio")[:12]
        _version["read_at"] = time.monotonic()
    return str(_version["value"])


def cache_key(version: str, origin: str, destination: str, day: date) -> str:
    return f"cache:trips:{version}:{origin}:{destination}:{day.isoformat()}"


def _encode(rows: list[TripRow]) -> str:
    return json.dumps([[r.trip_id, r.service_date.isoformat(), *astuple(r)[2:]] for r in rows])


def _decode(raw: str) -> list[TripRow]:
    return [TripRow(row[0], date.fromisoformat(row[1]), *row[2:]) for row in json.loads(raw)]


async def day_trips(origin: str, destination: str, day: date) -> list[TripRow]:
    """Cache-aside: GET de Redis i, si no hi és, PostgreSQL + SET ... EX 6 h."""
    started = time.perf_counter()
    key = cache_key(await horari_version(), origin, destination, day)
    raw = await redis.get(key)
    if raw is not None:
        rows, source = _decode(raw), "redis"
    else:
        rows, source = await day_trips_pg(origin, destination, day), "postgres"
        await redis.set(key, _encode(rows), ex=CACHE_TTL)
    timing = horari_timing.get()
    if timing is not None:
        timing.append((source, (time.perf_counter() - started) * 1000))
    return rows


async def find_trips(origin: str, destination: str, day: date, after_s: int, limit: int) -> list[TripRow]:
    """Els trens d'un dia que surten a partir de after_s (segons des de la mitjanit del dia de servei)."""
    rows = await day_trips(origin, destination, day)
    return [r for r in rows if r.departure_s >= after_s][:limit]


async def bench_day_trips(origin: str, destination: str, day: date, runs: int) -> tuple[float, float, int]:
    """Mateixa consulta, runs vegades a cada lloc: mediana de PostgreSQL i de Redis (GET + llegir el JSON), en ms."""
    pg_ms, redis_ms = [], []
    rows: list[TripRow] = []
    for _ in range(runs):
        started = time.perf_counter()
        rows = await day_trips_pg(origin, destination, day)
        pg_ms.append((time.perf_counter() - started) * 1000)
    key = cache_key(await horari_version(), origin, destination, day)
    await redis.set(key, _encode(rows), ex=CACHE_TTL)
    for _ in range(runs):
        started = time.perf_counter()
        _decode(await redis.get(key) or "[]")
        redis_ms.append((time.perf_counter() - started) * 1000)
    return statistics.median(pg_ms), statistics.median(redis_ms), len(rows)


# --- Redis: avisos dels viatgers (trip:{trip_id}:reports, bloc 3) -------------------

async def recent_report_counts(trip_ids: list[str], since_ms: int) -> dict[str, int]:
    """Quants reports té cada tren des de since_ms: un ZCOUNT per tren, tots en un sol viatge (pipeline).

    Només es llegeix la clau del bloc 3 (KEYS.md); el detall de cada report el mostra la seva pantalla.
    """
    if not trip_ids:
        return {}
    async with redis.pipeline(transaction=False) as pipe:
        for trip_id in trip_ids:
            pipe.zcount(f"trip:{trip_id}:reports", since_ms, "+inf")
        counts = await pipe.execute()
    return {trip_id: int(count) for trip_id, count in zip(trip_ids, counts, strict=True) if count}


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


# --- PostgreSQL: la cartera (tickets) (RF-06, RF-09) ----------------------------------

# --- PostgreSQL: taules dels habituals (RF-07) ------------------------------------------
#
# Són a db/postgres/init.sql, però init.sql només s'executa amb una base de dades nova:
# en una que ja existia, la primera crida les crea (tot és IF NOT EXISTS).

_SCHEMA_SQL = """
-- Trajectes habituals (bloc 2, RF-07): "Girona -> Sants, de dilluns a divendres, el de les 08:05"
CREATE TABLE IF NOT EXISTS habituals (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id              bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    origin_stop_id       text NOT NULL REFERENCES stations (stop_id),
    destination_stop_id  text NOT NULL REFERENCES stations (stop_id),
    departure            time NOT NULL,             -- hora de sortida de l'origen
    weekdays             smallint[] NOT NULL CHECK (cardinality(weekdays) BETWEEN 1 AND 7),  -- 0 dilluns ... 6 diumenge
    remind_min           smallint NOT NULL DEFAULT 15 CHECK (remind_min BETWEEN 0 AND 120),  -- avís, minuts abans
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, origin_stop_id, destination_stop_id, departure)
);

-- Quins dies ja s'ha posat a la cartera el tren d'un habitual. Així, si l'usuari el treu, no torna
CREATE TABLE IF NOT EXISTS habitual_days (
    habitual_id   bigint NOT NULL REFERENCES habituals (id) ON DELETE CASCADE,
    service_date  date NOT NULL,
    PRIMARY KEY (habitual_id, service_date)
);

ALTER TABLE tickets ADD COLUMN IF NOT EXISTS habitual_id bigint REFERENCES habituals (id) ON DELETE SET NULL;
-- Un mateix tren es pot guardar més d'un cop el mateix dia si és amb un altre tram (Girona -> Figueres i
-- Flaçà -> Figueres): no es pot repetir el mateix tren, dia, origen i destinació
ALTER TABLE tickets DROP CONSTRAINT IF EXISTS tickets_user_id_trip_id_service_date_key;
CREATE UNIQUE INDEX IF NOT EXISTS tickets_user_trip_stretch_key
    ON tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id);
"""
_schema_ready = False


async def ensure_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    async with pool.connection(timeout=5) as conn:
        await conn.execute(_SCHEMA_SQL)
    _schema_ready = True


class TicketExists(Exception):
    """L'usuari ja té aquest tren aquest dia i amb aquest mateix tram a la cartera (tickets_user_trip_stretch_key)."""


@dataclass(frozen=True)
class TicketRow:
    id: int
    trip_id: str
    service_date: date
    origin_id: str
    origin_name: str
    destination_id: str
    destination_name: str
    source: str
    route: str | None          # None si el tren ja no és a l'horari carregat
    route_color: str | None
    headsign: str | None
    departure_s: int | None
    arrival_s: int | None
    final_delay_s: int | None  # de stop_delays, si el tren ja ha arribat i se sap
    habitual_id: int | None = None  # si l'ha posat a la cartera un trajecte habitual (RF-07)


_TICKET_SQL = """
    SELECT tk.id, tk.trip_id, tk.service_date,
           tk.origin_stop_id, so.name, tk.destination_stop_id, sd.name, tk.source,
           r.short_name, r.color, t.headsign,
           extract(epoch FROM a.departure_time)::int,
           extract(epoch FROM b.arrival_time)::int,
           coalesce(
               (SELECT d.delay_seconds FROM stop_delays d
                 WHERE d.trip_id = tk.trip_id AND d.service_date = tk.service_date
                   AND d.stop_id = tk.destination_stop_id),
               (SELECT d.delay_seconds FROM stop_delays d
                 WHERE d.trip_id = tk.trip_id AND d.service_date = tk.service_date
                 ORDER BY d.recorded_at DESC LIMIT 1)
           ),
           tk.habitual_id
      FROM tickets tk
      JOIN stations so ON so.stop_id = tk.origin_stop_id
      JOIN stations sd ON sd.stop_id = tk.destination_stop_id
      LEFT JOIN trips t  ON t.trip_id = tk.trip_id
      LEFT JOIN routes r ON r.route_id = t.route_id
      LEFT JOIN LATERAL (SELECT departure_time FROM stop_times
                          WHERE trip_id = tk.trip_id AND stop_id = tk.origin_stop_id
                          ORDER BY stop_sequence LIMIT 1) a ON true
      LEFT JOIN LATERAL (SELECT arrival_time FROM stop_times
                          WHERE trip_id = tk.trip_id AND stop_id = tk.destination_stop_id
                          ORDER BY stop_sequence DESC LIMIT 1) b ON true
"""


async def list_tickets(user_id: int, since: date) -> list[TicketRow]:
    """Els trajectes de la cartera des del dia `since` (els més antics no cal mostrar-los)."""
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            _TICKET_SQL + " WHERE tk.user_id = %s AND tk.service_date >= %s ORDER BY tk.service_date, a.departure_time",
            (user_id, since),
        )
        rows = await cur.fetchall()
    return [TicketRow(*row) for row in rows]


async def get_ticket(user_id: int, ticket_id: int) -> TicketRow | None:
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(_TICKET_SQL + " WHERE tk.user_id = %s AND tk.id = %s", (user_id, ticket_id))
        row = await cur.fetchone()
    return TicketRow(*row) if row else None


async def trip_goes(trip_id: str, origin: str, destination: str) -> bool:
    """Si el tren passa per l'origen i després per la destinació."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT 1 FROM stop_times a
              JOIN stop_times b ON b.trip_id = a.trip_id AND b.stop_sequence > a.stop_sequence
             WHERE a.trip_id = %s AND a.stop_id = %s AND b.stop_id = %s
             LIMIT 1
            """,
            (trip_id, origin, destination),
        )
        return await cur.fetchone() is not None


async def create_ticket(
    user_id: int, trip_id: str, service_date: date, origin: str, destination: str, source: str = "manual"
) -> int:
    try:
        async with pool.connection(timeout=3) as conn:
            cur = await conn.execute(
                """
                INSERT INTO tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id, source)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (user_id, trip_id, service_date, origin, destination, source),
            )
            row = await cur.fetchone()
    except errors.UniqueViolation as exc:
        raise TicketExists(trip_id) from exc
    return int(row[0])


async def create_habitual_ticket(
    user_id: int, habitual_id: int, trip_id: str, service_date: date, origin: str, destination: str
) -> int | None:
    """El tren d'un habitual, a la cartera. None si ja hi era (l'usuari l'havia afegit a mà)."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            INSERT INTO tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id, habitual_id)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            (user_id, trip_id, service_date, origin, destination, habitual_id),
        )
        row = await cur.fetchone()
    return int(row[0]) if row else None


# --- PostgreSQL: trajectes habituals (RF-07) --------------------------------------------

@dataclass(frozen=True)
class HabitualRow:
    id: int
    origin_id: str
    origin_name: str
    destination_id: str
    destination_name: str
    departure: clock
    weekdays: list[int]
    remind_min: int


class HabitualExists(Exception):
    """L'usuari ja té aquest habitual (mateix trajecte i hora)."""


_HABITUAL_SQL = """
    SELECT h.id, h.origin_stop_id, so.name, h.destination_stop_id, sd.name, h.departure, h.weekdays, h.remind_min
      FROM habituals h
      JOIN stations so ON so.stop_id = h.origin_stop_id
      JOIN stations sd ON sd.stop_id = h.destination_stop_id
"""


async def list_habituals(user_id: int) -> list[HabitualRow]:
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(_HABITUAL_SQL + " WHERE h.user_id = %s ORDER BY h.departure", (user_id,))
        return [HabitualRow(*row) for row in await cur.fetchall()]


async def create_habitual(
    user_id: int, origin: str, destination: str, departure: clock, weekdays: list[int], remind_min: int
) -> int:
    await ensure_schema()
    try:
        async with pool.connection(timeout=3) as conn:
            cur = await conn.execute(
                """
                INSERT INTO habituals (user_id, origin_stop_id, destination_stop_id, departure, weekdays, remind_min)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
                """,
                (user_id, origin, destination, departure, weekdays, remind_min),
            )
            row = await cur.fetchone()
    except errors.UniqueViolation as exc:
        raise HabitualExists from exc
    return int(row[0])


async def update_habitual(user_id: int, habitual_id: int, weekdays: list[int], remind_min: int) -> bool:
    """Canvia els dies i l'avís. Retorna si l'habitual existia i era de l'usuari."""
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "UPDATE habituals SET weekdays = %s, remind_min = %s WHERE id = %s AND user_id = %s",
            (weekdays, remind_min, habitual_id, user_id),
        )
        return cur.rowcount > 0


async def get_habitual(user_id: int, habitual_id: int) -> HabitualRow | None:
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(_HABITUAL_SQL + " WHERE h.user_id = %s AND h.id = %s", (user_id, habitual_id))
        row = await cur.fetchone()
    return HabitualRow(*row) if row else None


async def habitual_tickets_from(habitual_id: int, since: date) -> list[tuple[int, date, int]]:
    """Els bitllets que l'habitual ja ha posat a la cartera des de since: (id, dia, sortida en segons)."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            """
            SELECT tk.id, tk.service_date, extract(epoch FROM st.departure_time)::int
              FROM tickets tk
              JOIN LATERAL (SELECT departure_time FROM stop_times
                             WHERE trip_id = tk.trip_id AND stop_id = tk.origin_stop_id
                             ORDER BY stop_sequence LIMIT 1) st ON true
             WHERE tk.habitual_id = %s AND tk.service_date >= %s
            """,
            (habitual_id, since),
        )
        return [(int(i), d, int(s)) for i, d, s in await cur.fetchall()]


async def delete_habitual(user_id: int, habitual_id: int) -> bool:
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute("DELETE FROM habituals WHERE id = %s AND user_id = %s", (habitual_id, user_id))
        return cur.rowcount > 0


async def pending_habituals(user_id: int, day: date) -> list[HabitualRow]:
    """Els habituals que toquen aquest dia de la setmana i que encara no s'han posat a la cartera."""
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            _HABITUAL_SQL + """
             WHERE h.user_id = %(user)s
               AND (extract(isodow FROM %(day)s::date)::int - 1) = ANY (h.weekdays)
               AND NOT EXISTS (SELECT 1 FROM habitual_days hd WHERE hd.habitual_id = h.id AND hd.service_date = %(day)s)
            """,
            {"user": user_id, "day": day},
        )
        return [HabitualRow(*row) for row in await cur.fetchall()]


async def users_with_habituals() -> list[int]:
    await ensure_schema()
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute("SELECT DISTINCT user_id FROM habituals ORDER BY user_id")
        return [int(row[0]) for row in await cur.fetchall()]


def _habituals_done_key(user_id: int, day: date) -> str:
    return f"user:{user_id}:habituals:{day.isoformat()}"


async def habituals_done(user_id: int, day: date) -> bool:
    """Si avui ja s'han posat a la cartera els trens dels habituals d'aquest usuari (EXISTS)."""
    return bool(await redis.exists(_habituals_done_key(user_id, day)))


async def mark_habituals_done(user_id: int, day: date) -> None:
    """La marca dura un dia i mig: l'endemà la clau és una altra i es torna a fer."""
    await redis.set(_habituals_done_key(user_id, day), 1, ex=36 * 3600)


async def delete_tickets(user_id: int, ticket_ids: list[int]) -> None:
    """Treu de la cartera aquests bitllets (només si són de l'usuari)."""
    if not ticket_ids:
        return
    async with pool.connection(timeout=3) as conn:
        await conn.execute("DELETE FROM tickets WHERE user_id = %s AND id = ANY(%s)", (user_id, ticket_ids))


async def unmark_habitual_days(habitual_id: int, since: date, weekdays: list[int]) -> None:
    """Oblida els dies a partir de since que ja no són de l'habitual: si algun dia s'hi torna a posar,
    el seu tren es tornarà a afegir a la cartera."""
    async with pool.connection(timeout=3) as conn:
        await conn.execute(
            """
            DELETE FROM habitual_days
             WHERE habitual_id = %s AND service_date >= %s
               AND NOT ((extract(isodow FROM service_date)::int - 1) = ANY (%s))
            """,
            (habitual_id, since, weekdays),
        )


async def mark_habitual_day(habitual_id: int, day: date) -> None:
    async with pool.connection(timeout=3) as conn:
        await conn.execute(
            "INSERT INTO habitual_days (habitual_id, service_date) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (habitual_id, day),
        )


# --- Redis: avisos abans de sortir (RF-07) -----------------------------------------------
#
# reminders:due és una cua d'avisos programats: membre = id del bitllet, puntuació = quan
# s'ha d'avisar (ms). El worker ingest/workers/reminders.py fa ZRANGEBYSCORE fins a ara,
# en treu cadascun amb ZREM (només un worker el pot treure) i l'envia (PUBLISH + LPUSH).

REMINDERS_KEY = "reminders:due"
AVISOS_KEEP = 20


async def schedule_reminder(ticket_id: int, when_ms: int) -> None:
    await redis.zadd(REMINDERS_KEY, {str(ticket_id): when_ms})


async def cancel_reminder(ticket_id: int) -> None:
    await redis.zrem(REMINDERS_KEY, str(ticket_id))


async def recent_avisos(user_id: int, limit: int) -> list[dict]:
    return [json.loads(raw) for raw in await redis.lrange(f"avisos:{user_id}", 0, limit - 1)]


def avisos_channel(user_id: int) -> str:
    return f"user:{user_id}:avisos"


async def delete_ticket(user_id: int, ticket_id: int) -> bool:
    """Només esborra els trajectes del mateix usuari. Retorna si n'ha esborrat cap."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute("DELETE FROM tickets WHERE id = %s AND user_id = %s", (ticket_id, user_id))
        return cur.rowcount > 0


async def stop_time(trip_id: str, stop_id: str) -> int | None:
    """Hora programada (segons GTFS) d'un tren en una parada: per a "Propera parada 08:19 → 08:26"."""
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "SELECT extract(epoch FROM departure_time)::int FROM stop_times WHERE trip_id = %s AND stop_id = %s "
            "ORDER BY stop_sequence LIMIT 1",
            (trip_id, stop_id),
        )
        row = await cur.fetchone()
    return int(row[0]) if row else None
