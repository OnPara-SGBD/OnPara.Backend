"""Worker d'estat en directe (bloc 1 · RD-03, RD-04, RD-05, RF-11, RF-13).

Llegeix stream:feed amb el consumer group "live" i manté l'estat actual de cada tren:
- train:{trip_id} (Hash, caduca 2 h si Renfe deixa de parlar-ne): retard, estat, propera
  parada i posició. És el que llegeixen l'API i els workers dels altres blocs.
- trains:geo (GEO): la posició de cada tren que circula, per al mapa i per al GPS del check-in.
  Quan un tren es cancel·la o acaba, se'n treu.
- Canal trains:all (Pub/Sub): l'estat del tren, només quan ha canviat alguna cosa. El mapa el
  rep pel WebSocket /ws/map de l'API.

S'executa com el servei "live" del docker-compose.
"""

import json
import logging
import math
import os
from datetime import datetime, timezone

import redis

from common.config import REDIS_URL
from workers._group import consume, redis_client

log = logging.getLogger("live")

STREAM = "stream:feed"
GROUP = "live"
GEO_KEY = "trains:geo"
CHANNEL = "trains:all"
LIVE_TTL = 2 * 3600       # train:{trip_id}: si Renfe en deixa de parlar, desapareix al cap de 2 h
MAX_AGE_S = 10 * 60       # un event més vell ja no és "en directe" (p. ex. en tornar d'una aturada llarga)
GONE = ("cancellat", "finalitzat")
WATCHED = ("status", "delay_s", "next_stop_id", "lat", "lon", "heading", "stop_status")  # si canvien, s'avisa el mapa

# Cap on va el tren (la fletxa del mapa), per ordre:
# 1. Si s'ha mogut 150 m o més des de la posició anterior, cap on s'ha mogut: és el que ha fet de debò
#    (dins dels túnels de Barcelona la via fa corbes i la recta cap a la parada enganya).
# 2. Si no, cap a la propera parada, si encara és a 300 m o més (més a prop, la fletxa giraria de cop).
# 3. Si no, cap on s'ha mogut, si ha estat més de 40 m (el GPS balla uns metres amb el tren aturat).
# 4. Si no, es manté la d'abans.
MOVED_SURE_M = 150
TOWARDS_STOP_MIN_M = 300
MOVED_MIN_M = 40
# STOPPED_AT, INCOMING_AT, IN_TRANSIT_TO de Renfe -> el que diu el mapa
STOP_STATUS = {"STOPPED_AT": "aturat", "INCOMING_AT": "arribant", "IN_TRANSIT_TO": "en_cami"}

_station_names: dict[str, str] = {}  # els noms de les estacions gairebé no canvien: es guarden aquí
_station_locs: dict[str, tuple[float, float] | None] = {}


def train_key(trip_id: str) -> str:
    return f"train:{trip_id}"


def station_name(r: redis.Redis, stop_id: str) -> str | None:
    """Nom de l'estació, de la fitxa station:{stop_id} que escriu el bloc 2 (HGET)."""
    if stop_id not in _station_names:
        name = r.hget(f"station:{stop_id}", "name")
        if not name:
            return None
        _station_names[stop_id] = name
    return _station_names[stop_id]


def station_loc(r: redis.Redis, stop_id: str | None) -> tuple[float, float] | None:
    """(lat, lon) de l'estació, del camp loc ("lon,lat") de station:{stop_id}."""
    if not stop_id:
        return None
    if stop_id not in _station_locs:
        loc = r.hget(f"station:{stop_id}", "loc")
        try:
            lon, lat = (float(x) for x in loc.split(","))
            _station_locs[stop_id] = (lat, lon)
        except (AttributeError, ValueError):
            return None  # no es desa: potser l'estació encara no s'ha carregat
    return _station_locs[stop_id]


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distància aproximada en metres entre dos punts (lat, lon). Prou bona per a uns quants km."""
    dy = (b[0] - a[0]) * 111_320
    dx = (b[1] - a[1]) * 111_320 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


def bearing(a: tuple[float, float], b: tuple[float, float]) -> int:
    """Rumb d'a cap a b en graus: 0 = nord, 90 = est, 180 = sud, 270 = oest."""
    dy = b[0] - a[0]
    dx = (b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return round(math.degrees(math.atan2(dx, dy))) % 360


def _position(state: dict[str, str]) -> tuple[float, float] | None:
    try:
        return float(state["lat"]), float(state["lon"])
    except (KeyError, ValueError):
        return None


def heading(r: redis.Redis, train: dict[str, str], old: dict[str, str]) -> int | None:
    """Cap on va el tren ara, o None si no se sap (llavors es manté el que hi havia)."""
    here = _position(train)
    if here is None:
        return None
    before = _position(old)
    moved = distance_m(before, here) if before else 0.0
    if before and moved >= MOVED_SURE_M:
        return bearing(before, here)
    stop = station_loc(r, train.get("next_stop_id"))
    if stop and distance_m(here, stop) >= TOWARDS_STOP_MIN_M:
        return bearing(here, stop)
    if before and moved >= MOVED_MIN_M:
        return bearing(before, here)
    return None


def too_old(event: dict[str, str], now: datetime | None = None) -> bool:
    try:
        when = datetime.fromisoformat(event["ts"].replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return True
    return ((now or datetime.now(timezone.utc)) - when).total_seconds() > MAX_AGE_S


def new_fields(r: redis.Redis, event: dict[str, str], old: dict[str, str]) -> dict[str, str]:
    """Els camps de train:{trip_id} que canvia aquest event (vegeu KEYS.md)."""
    fields = {"trip_id": event["trip_id"], "updated_at": event["ts"]}
    if event.get("route"):
        fields["route"] = event["route"]

    if event["type"] == "trip_update":
        fields["status"] = event.get("status", "en_curs")
        if "delay_s" in event:
            fields["delay_s"] = event["delay_s"]
        next_stop = event.get("next_stop_id")
        if next_stop and fields["status"] not in GONE:
            fields["next_stop_id"] = next_stop
            name = station_name(r, next_stop)
            if name:
                fields["next_stop_name"] = name
    else:  # vehicle_position
        fields["lat"], fields["lon"] = event["lat"], event["lon"]
        if event.get("current_status") in STOP_STATUS:
            fields["stop_status"] = STOP_STATUS[event["current_status"]]
        if not old.get("status"):
            fields["status"] = event.get("status", "en_curs")
    return fields


def handle_event(r: redis.Redis, event: dict[str, str]) -> bool:
    """Aplica un event de stream:feed. Retorna True si s'ha avisat el mapa."""
    trip_id = event.get("trip_id", "")
    if not trip_id or event.get("type") not in ("trip_update", "vehicle_position"):
        return False  # els avisos de línia (alert) no són l'estat de cap tren
    if too_old(event):
        return False

    key = train_key(trip_id)
    old = r.hgetall(key)
    if event["type"] == "vehicle_position" and old.get("status") in GONE:
        return False  # una posició que arriba tard d'un tren que ja ha acabat
    fields = new_fields(r, event, old)
    train = {**old, **fields}
    towards = heading(r, train, old)
    if towards is not None:
        fields["heading"] = train["heading"] = str(towards)

    pipe = r.pipeline(transaction=True)  # el Hash i el GEO canvien alhora
    pipe.hset(key, mapping=fields)
    if train.get("status") in GONE:
        pipe.hdel(key, "next_stop_id", "next_stop_name")
        train.pop("next_stop_id", None)
        train.pop("next_stop_name", None)
        pipe.zrem(GEO_KEY, trip_id)  # al mapa només hi surten els trens que circulen
    elif event["type"] == "vehicle_position":
        pipe.geoadd(GEO_KEY, (float(event["lon"]), float(event["lat"]), trip_id))
    pipe.expire(key, LIVE_TTL)
    pipe.execute()

    if any(old.get(f) != train.get(f) for f in WATCHED):
        r.publish(CHANNEL, json.dumps({"type": "estat", "train": train}, ensure_ascii=False))
        return True
    return False


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    r = redis_client(REDIS_URL)
    log.info("Worker en directe en marxa: %s -> train:{trip_id}, %s i %s", STREAM, GEO_KEY, CHANNEL)
    consume(r, STREAM, GROUP, os.getenv("HOSTNAME", "live-1"), lambda event: handle_event(r, event))


if __name__ == "__main__":
    main()
