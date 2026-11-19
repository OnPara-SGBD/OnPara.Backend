"""Carrega l'horari oficial de Renfe (GTFS estàtic) a PostgreSQL i l'índex d'estacions a Redis (bloc 2).

- RD-09: omple stations, routes, calendar, calendar_dates, trips, stop_times i shapes.
- RF-04: escriu cada estació a station:{stop_id} (Hash) i crea l'índex idx:stations
  de Redis Search, que fa servir la cerca d'estacions de l'API.

Renfe publica un fitxer nou cada dia (el calendari porta un servei per a cada data),
així que la càrrega es pot repetir tants cops com calgui:

- Tot passa dins d'una transacció: si alguna cosa falla, l'horari anterior es queda igual.
- Les dades de prova (prefix demo-) no es toquen.
- Les estacions no s'esborren mai, només s'actualitzen: la cartera (tickets) hi apunta.
- La cartera, els reports i els check-ins no depenen de trips, així que no es perden.

Ús:
    docker compose run --rm ingest python load_gtfs.py              # carrega ara
    docker compose run --rm ingest python load_gtfs.py --fitxer x.zip
    docker compose run --rm ingest python load_gtfs.py --nomes-index # només refà l'índex de Redis
    python load_gtfs.py --cada-dia   # el que fa el servei "horari" del docker-compose
"""

import argparse
import csv
import hashlib
import io
import re
import sys
import time
import unicodedata
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import psycopg
import redis
from redis.commands.search.field import GeoField, TagField, TextField
from redis.commands.search.index_definition import IndexDefinition, IndexType
from redis.exceptions import ResponseError

from common.config import DATABASE_URL, GTFS_ROUTE_PREFIX, GTFS_URL, REDIS_URL

MADRID = ZoneInfo("Europe/Madrid")
DAILY_HOUR = 5  # Renfe publica el fitxer de matinada; el mode --cada-dia el baixa a les 5

# --- Redis: índex d'estacions (vegeu db/redis/KEYS.md) -------------------------------

STATION_PREFIX = "station:"
STATION_INDEX = "idx:stations"
VERSION_KEY = "horari:versio"  # SHA-256 del darrer fitxer de Renfe carregat

# Noms populars que la gent escriu i que no s'assemblen prou al nom oficial perquè
# la cerca aproximada els trobi ("Barna Sants" -> Barcelona-Sants).
ALIASES = {
    "barcelona": ["barna", "bcn"],
    "aeroport": ["aeropuerto", "airport", "prat"],
    "estacio": ["estacion"],
    "sant": ["st"],
    "santa": ["sta"],
}


def normalize(text: str) -> str:
    """Minúscules i sense accents ni signes: "Maçanet-Massanes" -> "macanet massanes"."""
    text = unicodedata.normalize("NFKD", text.replace("l·l", "ll").replace("L·L", "LL"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def search_text(name: str) -> str:
    """Text que s'indexa: el nom normalitzat més els àlies de les seves paraules."""
    words = normalize(name).split()
    extra = [alias for word in words for alias in ALIASES.get(word, [])]
    return " ".join(words + extra)


def ensure_station_index(r: redis.Redis) -> None:
    """FT.CREATE idx:stations, si encara no existeix.

    L'índex vigila els Hash amb prefix station: i s'actualitza sol quan se n'escriu un.
    STOPWORDS 0: que paraules com "a" o "de" no es llencin.
    """
    try:
        r.ft(STATION_INDEX).info()
        return
    except ResponseError:
        pass
    r.ft(STATION_INDEX).create_index(
        [
            TextField("search", no_stem=True),  # nom normalitzat + àlies (on es busca)
            TextField("name", no_stem=True, weight=2.0),
            TagField("lines"),                  # "R11,R2": línies que hi paren
            GeoField("loc"),                    # "lon,lat": per buscar estacions a prop
        ],
        definition=IndexDefinition(prefix=[STATION_PREFIX], index_type=IndexType.HASH),
        stopwords=[],
    )


def index_stations(pg: psycopg.Connection, r: redis.Redis) -> int:
    """Copia les estacions de PostgreSQL (la font de veritat) a Redis. Retorna quantes."""
    rows = pg.execute(
        """
        SELECT s.stop_id, s.name, s.lat, s.lon,
               coalesce(string_agg(DISTINCT ro.short_name, ',' ORDER BY ro.short_name), '')
          FROM stations s
          LEFT JOIN stop_times st ON st.stop_id = s.stop_id
          LEFT JOIN trips t       ON t.trip_id = st.trip_id
          LEFT JOIN routes ro     ON ro.route_id = t.route_id
         GROUP BY s.stop_id, s.name, s.lat, s.lon
        """
    ).fetchall()
    ensure_station_index(r)
    pipe = r.pipeline(transaction=False)
    for stop_id, name, lat, lon, lines in rows:
        pipe.hset(
            f"{STATION_PREFIX}{stop_id}",
            mapping={
                "stop_id": stop_id,
                "name": name,
                "search": search_text(name),
                "lines": lines,
                "loc": f"{lon},{lat}",
            },
        )
    pipe.execute()
    return len(rows)


# --- Lectura del fitxer GTFS -------------------------------------------------------------

def download(url: str) -> bytes:
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        response = client.get(url)
        response.raise_for_status()
    return response.content


def read_csv(zf: zipfile.ZipFile, name: str):
    """Files d'un .txt del GTFS com a diccionaris, amb els espais sobrers treus
    (el fitxer de Renfe omple els camps amb espais: "R11  ")."""
    with zf.open(name) as raw:
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        for row in reader:
            yield {(k or "").strip(): (v or "").strip() for k, v in row.items()}


def gtfs_date(value: str) -> date:
    return datetime.strptime(value, "%Y%m%d").date()


def clean_long_name(value: str) -> str:
    """"Figueres      -Barcelona-Sants   " -> "Figueres - Barcelona-Sants"."""
    value = re.sub(r"\s+-\s*", " - ", value)
    return re.sub(r"\s{2,}", " ", value).strip()


class Feed:
    """El tros del GTFS de Renfe que ens interessa: només Rodalies de Catalunya."""

    def __init__(self, zf: zipfile.ZipFile, route_prefix: str) -> None:
        self.routes = [r for r in read_csv(zf, "routes.txt") if r["route_id"].startswith(route_prefix)]
        route_ids = {r["route_id"] for r in self.routes}

        self.trips = [t for t in read_csv(zf, "trips.txt") if t["route_id"] in route_ids]
        trip_ids = {t["trip_id"] for t in self.trips}
        services = {t["service_id"] for t in self.trips}
        shapes = {t["shape_id"] for t in self.trips if t["shape_id"]}

        # stop_times és el fitxer gran (centenars de MB): es llegeix fila a fila i
        # només es guarden les de Catalunya, com a tuples per ocupar poca memòria
        self.stop_times = [
            (s["trip_id"], int(s["stop_sequence"]), s["stop_id"], s["arrival_time"], s["departure_time"])
            for s in read_csv(zf, "stop_times.txt")
            if s["trip_id"] in trip_ids
        ]
        stop_ids = {s[2] for s in self.stop_times}

        self.stops = [s for s in read_csv(zf, "stops.txt") if s["stop_id"] in stop_ids]
        self.calendar = [c for c in read_csv(zf, "calendar.txt") if c["service_id"] in services]
        self.calendar_dates = (
            [c for c in read_csv(zf, "calendar_dates.txt") if c["service_id"] in services]
            if "calendar_dates.txt" in zf.namelist()
            else []
        )
        self.shapes = (
            [p for p in read_csv(zf, "shapes.txt") if p["shape_id"] in shapes]
            if "shapes.txt" in zf.namelist()
            else []
        )

    def headsigns(self) -> dict[str, str]:
        """Destinació de cada tren: si Renfe no la dona, la seva última parada."""
        names = {s["stop_id"]: s["stop_name"] for s in self.stops}
        last: dict[str, tuple[int, str]] = {}
        for trip_id, seq, stop_id, _, _ in self.stop_times:
            if trip_id not in last or seq > last[trip_id][0]:
                last[trip_id] = (seq, stop_id)
        return {trip_id: names.get(stop_id, "") for trip_id, (_, stop_id) in last.items()}


# --- Escriptura a PostgreSQL -----------------------------------------------------------

def copy_rows(cur: psycopg.Cursor, table: str, columns: str, rows) -> int:
    count = 0
    with cur.copy(f"COPY {table} ({columns}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)
            count += 1
    return count


def save(pg: psycopg.Connection, feed: Feed) -> dict[str, int]:
    """Substitueix l'horari de Renfe pel del fitxer, en una sola transacció."""
    headsigns = feed.headsigns()
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    with pg.transaction(), pg.cursor() as cur:
        # 1. Fora l'horari anterior (no les dades de prova). Esborrar trips esborra
        #    també els seus stop_times (ON DELETE CASCADE).
        cur.execute("DELETE FROM trips WHERE trip_id NOT LIKE 'demo-%'")
        cur.execute("DELETE FROM routes WHERE route_id NOT LIKE 'demo-%'")
        cur.execute("DELETE FROM calendar WHERE service_id NOT LIKE 'demo-%'")
        cur.execute("DELETE FROM calendar_dates WHERE service_id NOT LIKE 'demo-%'")
        cur.execute("DELETE FROM shapes WHERE shape_id NOT LIKE 'demo-%'")

        # 2. Estacions: s'actualitzen, no s'esborren (tickets hi té claus foranes)
        cur.executemany(
            """
            INSERT INTO stations (stop_id, name, lat, lon, parent_station)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (stop_id) DO UPDATE
               SET name = EXCLUDED.name, lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                   parent_station = EXCLUDED.parent_station
            """,
            [
                (s["stop_id"], s["stop_name"], float(s["stop_lat"]), float(s["stop_lon"]),
                 s.get("parent_station") or None)
                for s in feed.stops
            ],
        )

        # 3. La resta, amb COPY, que és molt més ràpid que un INSERT per fila
        counts = {"stations": len(feed.stops)}
        counts["routes"] = copy_rows(
            cur, "routes", "route_id, short_name, long_name, color, text_color",
            ((r["route_id"], r["route_short_name"], clean_long_name(r.get("route_long_name", "")),
              r.get("route_color") or None, r.get("route_text_color") or None) for r in feed.routes),
        )
        counts["calendar"] = copy_rows(
            cur, "calendar", ", ".join(days) + ", start_date, end_date, service_id",
            ([c[d] == "1" for d in days] + [gtfs_date(c["start_date"]), gtfs_date(c["end_date"]), c["service_id"]]
             for c in feed.calendar),
        )
        counts["calendar_dates"] = copy_rows(
            cur, "calendar_dates", "service_id, date, exception_type",
            ((c["service_id"], gtfs_date(c["date"]), int(c["exception_type"])) for c in feed.calendar_dates),
        )
        counts["trips"] = copy_rows(
            cur, "trips", "trip_id, route_id, service_id, headsign, direction_id, shape_id",
            ((t["trip_id"], t["route_id"], t["service_id"], t.get("trip_headsign") or headsigns.get(t["trip_id"]),
              int(t["direction_id"]) if t.get("direction_id") else None, t["shape_id"] or None)
             for t in feed.trips),
        )
        # Les hores van com a text ("24:30:00") i PostgreSQL les converteix a interval
        counts["stop_times"] = copy_rows(
            cur, "stop_times", "trip_id, stop_sequence, stop_id, arrival_time, departure_time", feed.stop_times
        )
        counts["shapes"] = copy_rows(
            cur, "shapes", "shape_id, pt_sequence, lat, lon",
            ((p["shape_id"], int(p["shape_pt_sequence"]), float(p["shape_pt_lat"]), float(p["shape_pt_lon"]))
             for p in feed.shapes),
        )
    return counts


# --- Execució ---------------------------------------------------------------------------

def load(zip_bytes: bytes, version: str = "") -> None:
    started = time.monotonic()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        feed = Feed(zf, GTFS_ROUTE_PREFIX)
    if not feed.trips:
        raise SystemExit(f"El fitxer no té cap tren amb route_id que comenci per {GTFS_ROUTE_PREFIX!r}")
    with psycopg.connect(DATABASE_URL) as pg, redis.Redis.from_url(REDIS_URL, decode_responses=True) as r:
        counts = save(pg, feed)
        indexed = index_stations(pg, r)
        if version:
            r.set(VERSION_KEY, version)
    print(
        "Horari carregat en {:.0f} s: {}. {} estacions a Redis Search.".format(
            time.monotonic() - started, ", ".join(f"{v} {k}" for k, v in counts.items()), indexed
        ),
        flush=True,
    )


def load_from_renfe(force: bool = False) -> None:
    """Baixa el fitxer de Renfe i el carrega si és diferent del que ja hi ha.

    Es compara el contingut (SHA-256) i no la data: Renfe té diversos servidors
    i cadascun dona un Last-Modified una mica diferent per al mateix fitxer.
    """
    print(f"Baixant l'horari de {GTFS_URL}...", flush=True)
    content = download(GTFS_URL)
    version = hashlib.sha256(content).hexdigest()
    with redis.Redis.from_url(REDIS_URL, decode_responses=True) as r:
        current = r.get(VERSION_KEY)
    if not force and current == version:
        print("L'horari ja és el darrer de Renfe: no cal tornar-lo a carregar.", flush=True)
        return
    load(content, version)


def seconds_until_next_run(now: datetime | None = None) -> float:
    now = now or datetime.now(MADRID)
    target = now.replace(hour=DAILY_HOUR, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def run_daily() -> None:
    """Carrega l'horari ara i després cada dia a les 5 (Renfe el renova cada dia)."""
    while True:
        try:
            load_from_renfe()
            wait = seconds_until_next_run()
        except Exception as exc:  # que el servei no s'aturi per un error de xarxa
            print(f"No s'ha pogut carregar l'horari: {exc}. Es torna a provar d'aquí a 30 min.", flush=True)
            wait = 30 * 60
        time.sleep(wait)


def main() -> None:
    parser = argparse.ArgumentParser(description="Carrega l'horari de Renfe (GTFS) a PostgreSQL i Redis")
    parser.add_argument("--fitxer", help="Fer servir un zip GTFS local en lloc de baixar-lo")
    parser.add_argument("--forcar", action="store_true", help="Carregar-lo encara que sigui el mateix")
    parser.add_argument("--nomes-index", action="store_true", help="Només refer l'índex d'estacions de Redis")
    parser.add_argument("--cada-dia", action="store_true", help="Carregar-lo ara i cada matí")
    args = parser.parse_args()

    if args.nomes_index:
        with psycopg.connect(DATABASE_URL) as pg, redis.Redis.from_url(REDIS_URL, decode_responses=True) as r:
            print(f"{index_stations(pg, r)} estacions indexades a Redis Search.")
    elif args.fitxer:
        with open(args.fitxer, "rb") as f:
            load(f.read())
    elif args.cada_dia:
        run_daily()
    else:
        load_from_renfe(force=args.forcar)


if __name__ == "__main__":
    sys.exit(main())
