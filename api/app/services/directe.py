"""Bloc 1 · Renfe en directe i mapa: lògica de negoci.

Els endpoints de routers/directe.py criden aquestes funcions, i aquestes criden
repositories/directe_repo.py per llegir i escriure a Redis i PostgreSQL.
"""

import json
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.repositories import directe_repo
from app.schemas.directe import (
    ArrivalOut,
    MapLineOut,
    MapStationOut,
    PathStopOut,
    StationArrivalsOut,
    TrainOut,
    TrainPathOut,
)

MADRID = ZoneInfo("Europe/Madrid")

SIMPLIFY_M = 200   # dels recorreguts només es guarda un punt cada 200 m: prou per al mapa
SAME_ENDS_M = 1500  # anada i tornada: si comencen i acaben a menys d'1,5 km, és el mateix traçat


def _int(value: str | None) -> int | None:
    try:
        return int(float(value)) if value not in (None, "") else None
    except ValueError:
        return None


def _float(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def age_s(updated_at: str | None, now: datetime | None = None) -> int | None:
    """Fa quants segons de la dada de Renfe (RF-15)."""
    if not updated_at:
        return None
    try:
        when = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0, int(((now or datetime.now(timezone.utc)) - when).total_seconds()))


def departure_at(first_s: int | None, delay_s: int | None, now: datetime | None = None) -> datetime | None:
    """Quan surt (o va sortir) el tren de la primera parada: horari d'avui + retard, hora local."""
    if first_s is None:
        return None
    day = (now or datetime.now(MADRID)).astimezone(MADRID).date()
    midnight = datetime(day.year, day.month, day.day, tzinfo=MADRID)
    return midnight + timedelta(seconds=first_s + (delay_s or 0))


def train_out(state: dict[str, str], trip_id: str | None = None, info: tuple | None = None) -> TrainOut:
    """info = (destinació, color de la línia[, sortida en segons]), de l'horari."""
    status = state.get("status")
    headsign, color, first_s = (tuple(info or ()) + (None, None, None))[:3]
    delay_s = _int(state.get("delay_s"))
    return TrainOut(
        trip_id=trip_id or state["trip_id"],
        route=state.get("route") or None,
        headsign=headsign,
        route_color=f"#{color}" if color else None,
        status=status if status in ("programat", "en_curs", "cancellat", "finalitzat") else None,
        delay_s=delay_s,
        departure_at=departure_at(first_s, delay_s),
        next_stop_id=state.get("next_stop_id") or None,
        next_stop_name=state.get("next_stop_name") or None,
        lat=_float(state.get("lat")),
        lon=_float(state.get("lon")),
        heading=_int(state.get("heading")),
        stop_status=stop if (stop := state.get("stop_status")) in ("aturat", "arribant", "en_cami") else None,
        updated_at=state.get("updated_at") or None,
        age_s=age_s(state.get("updated_at")),
    )


async def get_train(trip_id: str) -> TrainOut | None:
    state = await directe_repo.get_train(trip_id)
    if not state:
        return None
    info = await directe_repo.get_trip_info([trip_id])
    return train_out(state, trip_id, info.get(trip_id))


# Al mapa només hi surten els trens dels quals Renfe ha dit alguna cosa fa poc (cada 20-30 s).
# Renfe deixa de publicar alguns trens abans que arribin: el recol·lector ja no els dona per
# acabats (vegeu collector.py), però al mapa no han de quedar quiets amb una posició de fa mitja
# hora. La cartera, els propers trens i el trajecte continuen fent servir l'última dada.
MAP_STALE_S = 5 * 60


async def get_map_trains(route: str | None = None) -> list[TrainOut]:
    states = [
        s for s in await directe_repo.get_map_trains()
        if s.get("lat") and s.get("lon") and (age_s(s.get("updated_at")) or 0) <= MAP_STALE_S
    ]
    if route:
        states = [s for s in states if (s.get("route") or "").upper() == route.upper()]
    # La destinació i el color no són a Redis (no canvien mai): surten de l'horari, d'un sol cop
    info = await directe_repo.get_trip_info([s["trip_id"] for s in states])
    trains = [train_out(s, info=info.get(s["trip_id"])) for s in states]
    return sorted(trains, key=lambda t: (t.route or "", t.trip_id))


# --- Recorreguts de les línies ----------------------------------------------------

def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distància aproximada en metres entre dos punts (lat, lon). Prou bona per a uns pocs km."""
    lat = math.radians((a[0] + b[0]) / 2)
    dx = math.radians(b[1] - a[1]) * math.cos(lat)
    dy = math.radians(b[0] - a[0])
    return 6_371_000 * math.hypot(dx, dy)


def simplify(points: list[tuple[float, float]], min_m: float = SIMPLIFY_M) -> list[tuple[float, float]]:
    """Es queda amb un punt cada min_m metres (i sempre el primer i l'últim)."""
    if len(points) <= 2:
        return points
    kept = [points[0]]
    for point in points[1:-1]:
        if distance_m(kept[-1], point) >= min_m:
            kept.append(point)
    kept.append(points[-1])
    return kept


def same_track(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> bool:
    """Si b és el mateix traçat que a (en el mateix sentit o al revés): els extrems coincideixen."""
    def close(p, q):
        return distance_m(p, q) <= SAME_ENDS_M
    return (close(a[0], b[0]) and close(a[-1], b[-1])) or (close(a[0], b[-1]) and close(a[-1], b[0]))


def build_lines(rows) -> list[MapLineOut]:
    """De les files (línia, color, color del text, nom, shape, lat, lon) a una línia per short_name.

    Cada línia té un recorregut per sentit; com que al mapa l'anada i la tornada es dibuixen
    igual, només se'n guarda un. Si una línia té branques diferents, es guarden totes.
    """
    lines: dict[str, dict] = {}
    for route, color, text_color, name, shape_id, lat, lon in rows:
        line = lines.setdefault(route, {"color": color, "text_color": text_color, "name": name, "shapes": {}})
        line["shapes"].setdefault(shape_id, []).append((round(lat, 4), round(lon, 4)))  # 4 decimals ≈ 10 m
    result = []
    for route, line in sorted(lines.items()):
        paths: list[list[tuple[float, float]]] = []
        for points in sorted(line["shapes"].values(), key=len, reverse=True):  # el més detallat primer
            if not any(same_track(existing, points) for existing in paths):
                paths.append(simplify(points))
        result.append(MapLineOut(
            route=route,
            color=f"#{line['color'] or '6B7280'}",
            text_color=f"#{line['text_color'] or 'FFFFFF'}",
            name=line["name"] or None,
            paths=paths,
        ))
    return result


async def get_map_lines() -> list[MapLineOut]:
    """Cache-aside: primer Redis (GET); si no hi és, PostgreSQL, i es guarda a Redis (SET ... EX)."""
    version = await directe_repo.horari_version()
    cached = await directe_repo.get_cached_lines(version)
    if cached:
        return [MapLineOut.model_validate(item) for item in json.loads(cached)]
    lines = build_lines(await directe_repo.get_line_shapes())
    await directe_repo.save_cached_lines(version, json.dumps([line.model_dump() for line in lines]))
    return lines


# --- Estacions i propers trens ------------------------------------------------------

ARRIVALS_BEFORE_S = 60 * 60   # un tren que havia de passar fa una hora pot arribar ara si porta retard
ARRIVALS_AFTER_S = 2 * 3600   # i els que passaran les properes dues hores
ARRIVALS_LIMIT = 8
PATH_SIMPLIFY_M = 60          # el traçat d'un sol tren es dibuixa més fi que el de les línies


def _lines(raw: str | None) -> list[str]:
    return sorted({x for x in (raw or "").split(",") if x}, key=lambda r: (len(r), r))


def hhmm(seconds: int) -> str:
    """Segons des de la mitjanit (GTFS pot passar de 24 h) -> "HH:MM"."""
    minutes = (seconds // 60) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


async def get_map_stations() -> list[MapStationOut]:
    stations = []
    for stop_id, name, lines, loc in await directe_repo.map_stations():
        try:
            lon, lat = (float(x) for x in loc.split(","))
        except ValueError:
            continue
        stations.append(MapStationOut(stop_id=stop_id, name=name, lat=round(lat, 5), lon=round(lon, 5), lines=_lines(lines)))
    return sorted(stations, key=lambda s: s.name)


def pick_arrivals(rows, states: dict[str, dict[str, str]], next_stops: dict[tuple[str, str], tuple[int, int]],
                  now_s: int, limit: int = ARRIVALS_LIMIT) -> list[ArrivalOut]:
    """Els propers trens que encara no han passat, ordenats per quan arribaran.

    - Si Renfe en parla (train:{trip_id}): hora prevista = horari + retard. Si la seva propera
      parada ja és més enllà d'aquesta estació, ja hi ha passat. Si ha acabat, no surt.
    - El retard és com a mínim el que fa que havia de ser a la propera parada: si encara no hi
      ha arribat, no hi pot arribar abans d'ara (a vegades Renfe diu 0 i el tren va molt tard).
    - Un tren que encara no ha sortit de l'origen sempre és per venir.
    - Si Renfe no en parla: encara no ha sortit (o no circula). Surt amb l'hora de l'horari,
      només si encara no ha passat l'hora.
    """
    result: list[ArrivalOut] = []
    for row in rows:
        live = states.get(row.trip_id, {})
        status = live.get("status") if live.get("status") in ("programat", "en_curs", "cancellat", "finalitzat") else None
        if status == "finalitzat":
            # Renfe deixa de publicar alguns trens abans d'arribar: si per horari encara ha de
            # passar per aquí d'aquí a més de 10 min, surt amb l'hora de l'horari (sense directe)
            if row.time_s + max(_int(live.get("delay_s")) or 0, 0) <= now_s + 600:
                continue
            status, live = None, {}
        delay = _int(live.get("delay_s")) if status == "en_curs" else None
        next_stop = next_stops.get((row.trip_id, live.get("next_stop_id", ""))) if status == "en_curs" else None
        if next_stop is not None and row.first_s + (delay or 0) <= now_s:  # ja circula
            delay = max(delay or 0, now_s - next_stop[1])
        expected_s = row.time_s + (delay or 0)
        departed = row.first_s + (delay or 0) <= now_s
        if next_stop is not None:
            # La propera parada ja és més enllà: aquí ja hi ha passat. Si encara no ha sortit de
            # l'origen, no: Renfe ja posa la propera parada als trens que esperen per sortir.
            if next_stop[0] > row.stop_sequence and departed:
                continue
        elif expected_s < now_s - 60:
            continue      # sense dades de Renfe i l'hora ja ha passat
        result.append(ArrivalOut(
            trip_id=row.trip_id,
            route=row.route,
            route_color=f"#{row.route_color}" if row.route_color else None,
            headsign=row.headsign,
            origin=row.origin,
            scheduled=hhmm(row.time_s),
            expected=hhmm(expected_s) if delay is not None else None,
            delay_s=delay,
            minutes=max(0, round((expected_s - now_s) / 60)),
            status=status,
            ends_here=row.ends_here,
        ))
    result.sort(key=lambda a: (a.minutes, a.scheduled))
    return result[:limit]


async def get_station_arrivals(stop_id: str, now: datetime | None = None) -> StationArrivalsOut | None:
    station = await directe_repo.get_station(stop_id)
    if not station:
        return None
    now = (now or datetime.now(MADRID)).astimezone(MADRID)
    now_s = now.hour * 3600 + now.minute * 60 + now.second
    rows = await directe_repo.station_arrivals(stop_id, now.date(), max(0, now_s - ARRIVALS_BEFORE_S), now_s + ARRIVALS_AFTER_S)
    states = await directe_repo.live_states([r.trip_id for r in rows])
    pairs = [(trip_id, st["next_stop_id"]) for trip_id, st in states.items() if st.get("next_stop_id")]
    next_stops = await directe_repo.stop_sequences(pairs)
    return StationArrivalsOut(
        stop_id=stop_id,
        name=station.get("name", stop_id),
        lines=_lines(station.get("lines")),
        arrivals=pick_arrivals(rows, states, next_stops, now_s),
    )


# --- Trajecte d'un tren ---------------------------------------------------------------

def clip_shape(points: list[tuple[float, float]], first: tuple[float, float],
               last: tuple[float, float]) -> list[tuple[float, float]]:
    """El tros del traçat entre la primera i l'última parada del tren.

    Renfe fa servir el mateix traçat per a tota la línia: un tren curt (Mataró -> L'Hospitalet)
    té el traçat sencer de la R1 (Maçanet -> Molins). Es retalla pels punts més propers a les dues
    parades, en el sentit del tren.
    """
    if len(points) < 2:
        return points

    def nearest(target: tuple[float, float]) -> int:
        return min(range(len(points)), key=lambda i: distance_m(points[i], target))

    a, b = nearest(first), nearest(last)
    if a == b:
        return [first, last]
    return points[a:b + 1] if a < b else points[b:a + 1][::-1]


async def get_train_path(trip_id: str) -> TrainPathOut | None:
    header, stops, shape = await directe_repo.trip_path(trip_id)
    if header is None:
        return None
    route, color, headsign = header
    live = await directe_repo.get_train(trip_id)
    status = live.get("status") if live.get("status") in ("programat", "en_curs", "cancellat", "finalitzat") else None
    now = datetime.now(MADRID)
    now_s = now.hour * 3600 + now.minute * 60 + now.second
    if status == "finalitzat" and stops and stops[-1][4] + max(_int(live.get("delay_s")) or 0, 0) > now_s + 600:
        status = None  # Renfe n'ha deixat de parlar abans d'hora: horari previst, sense directe
    delay = _int(live.get("delay_s")) if status == "en_curs" else None
    next_stop = live.get("next_stop_id") if status == "en_curs" else None
    next_index = next((i for i, st in enumerate(stops) if st[0] == next_stop), None)
    if stops and next_index is not None and stops[0][4] + (delay or 0) > now_s:
        next_index = 0  # encara espera a l'origen: Renfe ja li posa la 2a parada com a propera
    elif next_index is not None:  # com a les arribades: no pot arribar a la propera parada abans d'ara
        delay = max(delay or 0, now_s - stops[next_index][4])
    path_stops = [
        PathStopOut(
            stop_id=stop_id,
            name=name,
            lat=round(lat, 5),
            lon=round(lon, 5),
            scheduled=hhmm(time_s),
            expected=hhmm(time_s + delay) if delay is not None else None,
            passed=status == "finalitzat" or (next_index is not None and i < next_index),
            is_next=next_index == i,
        )
        for i, (stop_id, name, lat, lon, time_s) in enumerate(stops)
    ]
    points = [(round(lat, 5), round(lon, 5)) for lat, lon in shape]
    if len(points) < 2 or len(path_stops) < 2:  # sense traçat: es dibuixa de parada a parada
        points = [(st.lat, st.lon) for st in path_stops]
    else:
        points = clip_shape(points, (path_stops[0].lat, path_stops[0].lon), (path_stops[-1].lat, path_stops[-1].lon))
    return TrainPathOut(
        trip_id=trip_id,
        route=route,
        route_color=f"#{color}" if color else None,
        headsign=headsign,
        status=status,
        delay_s=delay,
        shape=simplify(points, PATH_SIMPLIFY_M),
        stops=path_stops,
    )
