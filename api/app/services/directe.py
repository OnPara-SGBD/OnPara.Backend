"""Bloc 1 · Renfe en directe i mapa: lògica de negoci.

Els endpoints de routers/directe.py criden aquestes funcions, i aquestes criden
repositories/directe_repo.py per llegir i escriure a Redis i PostgreSQL.
"""

import json
import math
from datetime import datetime, timezone

from app.repositories import directe_repo
from app.schemas.directe import MapLineOut, TrainOut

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


def train_out(state: dict[str, str], trip_id: str | None = None,
              info: tuple[str | None, str | None] | None = None) -> TrainOut:
    """info = (destinació, color de la línia), de l'horari."""
    status = state.get("status")
    headsign, color = info or (None, None)
    return TrainOut(
        trip_id=trip_id or state["trip_id"],
        route=state.get("route") or None,
        headsign=headsign,
        route_color=f"#{color}" if color else None,
        status=status if status in ("programat", "en_curs", "cancellat", "finalitzat") else None,
        delay_s=_int(state.get("delay_s")),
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


async def get_map_trains(route: str | None = None) -> list[TrainOut]:
    states = [s for s in await directe_repo.get_map_trains() if s.get("lat") and s.get("lon")]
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
