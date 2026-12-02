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
WATCHED = ("status", "delay_s", "next_stop_id", "lat", "lon")  # si canvia algun d'aquests, s'avisa el mapa

_station_names: dict[str, str] = {}  # els noms de les estacions gairebé no canvien: es guarden aquí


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
