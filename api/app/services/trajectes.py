"""Bloc 2 · Horaris, trajectes i cartera: lògica de negoci.

Els endpoints de routers/trajectes.py criden aquestes funcions, i aquestes criden
repositories/trajectes_repo.py per llegir i escriure a Redis i PostgreSQL.

Repartiment de les dades del bloc:
- Cerca d'estacions: Redis Search (idx:stations), perquè ha de respondre a cada tecla.
- Trens d'un trajecte i cartera: PostgreSQL, perquè són consultes relacionals sobre
  l'horari (JOIN de stop_times amb ell mateix i el calendari) i dades que han de durar.
- Retard en directe de cada tren: Redis (train:{trip_id}, l'escriu el bloc 1).
"""

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import TripRow
from app.schemas.trajectes import LiveOut, RecentSearchOut, StationOut, StationRef, TripOptionOut

MADRID = ZoneInfo("Europe/Madrid")
DAY_S = 24 * 3600
STATION_RESULTS = 8
TRIP_RESULTS = 20
# Un tren que havia de sortir fa poc pot no haver sortit encara si porta retard
# ("08:05 · ara mateix +7 min" del disseny): es busca des d'una mica abans d'ara.
LOOKBACK_S = 30 * 60


def now_local() -> datetime:
    return datetime.now(MADRID)


# --- Cerca d'estacions (RF-04) ----------------------------------------------------------

def normalize(text: str) -> str:
    """El mateix que ingest/load_gtfs.py: "Maçanet-Massanes" -> "macanet massanes"."""
    text = unicodedata.normalize("NFKD", text.replace("l·l", "ll").replace("L·L", "LL"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def station_query(text: str) -> str | None:
    """Converteix el que escriu l'usuari en una consulta de Redis Search tolerant a errors.

    Per a cada paraula: prefix (mentre escriu: "giro" -> "girona") i, si és prou llarga,
    distància de Levenshtein 1 o 2 ("gerona" -> "girona"). Totes les paraules han de casar.
    "Barna Sants" -> "(barna*|%barna%) (sants*|%sants%)"; "barna" és un àlies de Barcelona.
    Les paraules normalitzades només tenen lletres i números, així que no cal escapar res.
    """
    parts = []
    for word in normalize(text).split():
        if len(word) < 2:
            continue  # Redis Search no fa prefixos d'una lletra
        options = [f"{word}*"]
        if len(word) >= 4:
            options.append(f"%{word}%")
        if len(word) >= 7:
            options.append(f"%%{word}%%")
        parts.append("(" + "|".join(options) + ")")
    return " ".join(parts) or None


async def search_stations(text: str) -> list[StationOut]:
    query = station_query(text)
    if query is None:
        return []
    docs = await trajectes_repo.search_stations(query, STATION_RESULTS)
    return [
        StationOut(stop_id=d["stop_id"], name=d["name"], lines=[x for x in d["lines"].split(",") if x])
        for d in docs
    ]


# --- Trens d'un trajecte (RF-05) -----------------------------------------------------

def hhmm(seconds: int) -> str:
    """Segons des de la mitjanit del dia de servei a "HH:MM" (25:10 -> 01:10)."""
    minutes = (seconds // 60) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def at(service_date: date, seconds: int) -> datetime:
    """Data i hora reals d'un temps GTFS (que pot passar de 24:00)."""
    return datetime.combine(service_date, time(0), MADRID) + timedelta(seconds=seconds)


def live_from(state: dict[str, str] | None) -> LiveOut | None:
    if not state:
        return None
    delay = state.get("delay_s")
    return LiveOut(
        status=state.get("status") or None,
        delay_s=int(float(delay)) if delay not in (None, "") else None,
        next_stop_id=state.get("next_stop_id") or None,
        next_stop_name=state.get("next_stop_name") or None,
        updated_at=state.get("updated_at") or None,
    )


def trip_option(row: TripRow, state: dict[str, str] | None) -> TripOptionOut:
    return TripOptionOut(
        trip_id=row.trip_id,
        service_date=row.service_date,
        route=row.route,
        route_color=row.route_color,
        headsign=row.headsign,
        departure=hhmm(row.departure_s),
        arrival=hhmm(row.arrival_s),
        departure_at=at(row.service_date, row.departure_s),
        arrival_at=at(row.service_date, row.arrival_s),
        duration_min=(row.arrival_s - row.departure_s) // 60,
        live=live_from(state),
    )


def still_to_leave(option: TripOptionOut, now: datetime) -> bool:
    """Si el tren encara no ha sortit de l'origen, comptant-hi el retard en directe."""
    delay = option.live.delay_s if option.live and option.live.delay_s else 0
    return option.departure_at + timedelta(seconds=max(delay, 0)) >= now - timedelta(minutes=1)


async def find_trips(origin: str, destination: str, day: date | None = None, limit: int = TRIP_RESULTS) -> list[TripOptionOut]:
    """Trens que fan origen -> destinació a partir d'ara (o tot el dia, si és un altre dia)."""
    now = now_local()
    today = now.date()
    day = day or today
    if day != today:
        rows = await trajectes_repo.find_trips(origin, destination, day, 0, limit)
    else:
        seconds_now = now.hour * 3600 + now.minute * 60 + now.second
        after = max(seconds_now - LOOKBACK_S, 0)
        # Els trens de matinada del servei d'ahir tenen hores de més de 24:00 ("24:40")
        rows = await trajectes_repo.find_trips(origin, destination, today - timedelta(days=1), after + DAY_S, limit)
        rows += await trajectes_repo.find_trips(origin, destination, today, after, limit)

    states = await trajectes_repo.live_states([r.trip_id for r in rows])
    options = [trip_option(r, states.get(r.trip_id)) for r in rows]
    if day == today:
        options = [o for o in options if still_to_leave(o, now)]
    options.sort(key=lambda o: o.departure_at)
    return options[:limit]


# --- Trajectes consultats sense guardar (RF-10) ----------------------------------------

async def remember_search(user_id: int, origin: str, destination: str) -> None:
    await trajectes_repo.add_recent_search(user_id, origin, destination)


async def recent_searches(user_id: int) -> list[RecentSearchOut]:
    pairs = await trajectes_repo.get_recent_searches(user_id)
    names = await trajectes_repo.get_station_names(sorted({s for pair in pairs for s in pair}))
    result = []
    for origin, destination in pairs:
        if origin not in names or destination not in names:
            continue  # una estació que ja no existeix
        upcoming = await find_trips(origin, destination, limit=1)
        result.append(
            RecentSearchOut(
                origin=StationRef(stop_id=origin, name=names[origin]),
                destination=StationRef(stop_id=destination, name=names[destination]),
                next_trip=upcoming[0] if upcoming else None,
            )
        )
    return result
