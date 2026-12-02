# Tests del worker en directe (docker compose exec ingest pytest tests/test_live.py)

import json
from datetime import datetime, timedelta, timezone

from workers import live
from workers.live import handle_event


def now_iso(minutes_ago: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakePipeline:
    def __init__(self, r):
        self.r, self.ops = r, []

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.ops.append((name, args, kwargs))

    def execute(self):
        for name, args, kwargs in self.ops:
            getattr(self.r, name)(*args, **kwargs)
        return []


class FakeRedis:
    def __init__(self, stations=None):
        self.hashes = {f"station:{k}": {"name": v} for k, v in (stations or {}).items()}
        self.geo, self.ttl, self.published = {}, {}, []

    def pipeline(self, transaction=True):
        return FakePipeline(self)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    def hdel(self, key, *fields):
        for field in fields:
            self.hashes.get(key, {}).pop(field, None)

    def expire(self, key, seconds):
        self.ttl[key] = seconds

    def geoadd(self, key, values):
        lon, lat, member = values
        self.geo[member] = (lon, lat)

    def zrem(self, key, member):
        self.geo.pop(member, None)

    def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))


def setup_function():
    live._station_names.clear()


def test_trip_update_writes_the_hash_with_station_name():
    r = FakeRedis({"78506": "Manresa"})
    handle_event(r, {"type": "trip_update", "trip_id": "5135X1R4", "route": "R4", "status": "en_curs",
                     "delay_s": "540", "stop_id": "78506", "next_stop_id": "78506", "ts": now_iso()})
    train = r.hashes["train:5135X1R4"]
    assert train["delay_s"] == "540" and train["status"] == "en_curs"
    assert train["next_stop_name"] == "Manresa"
    assert r.ttl["train:5135X1R4"] == 2 * 3600
    assert r.published[0][0] == "trains:all"


def test_position_goes_to_geo_and_hash():
    r = FakeRedis()
    handle_event(r, {"type": "vehicle_position", "trip_id": "5135X1R4", "route": "R4", "lat": "41.72",
                     "lon": "1.82", "status": "en_curs", "ts": now_iso()})
    assert r.geo["5135X1R4"] == (1.82, 41.72)
    assert (r.hashes["train:5135X1R4"]["lat"], r.hashes["train:5135X1R4"]["status"]) == ("41.72", "en_curs")


def test_only_publishes_when_something_changed():
    r = FakeRedis()
    event = {"type": "trip_update", "trip_id": "5135X1R4", "status": "en_curs", "delay_s": "60", "ts": now_iso()}
    assert handle_event(r, event) is True
    assert handle_event(r, dict(event)) is False   # el mateix retard 30 s després: no cal avisar
    assert handle_event(r, {**event, "delay_s": "120"}) is True


def test_finished_train_leaves_the_map():
    r = FakeRedis()
    handle_event(r, {"type": "vehicle_position", "trip_id": "5135X1R4", "lat": "41.7", "lon": "1.8", "ts": now_iso()})
    handle_event(r, {"type": "trip_update", "trip_id": "5135X1R4", "status": "en_curs", "next_stop_id": "1", "ts": now_iso()})
    handle_event(r, {"type": "trip_update", "trip_id": "5135X1R4", "status": "finalitzat", "ts": now_iso()})
    assert "5135X1R4" not in r.geo
    assert r.hashes["train:5135X1R4"]["status"] == "finalitzat"
    assert "next_stop_id" not in r.hashes["train:5135X1R4"]
    # una posició que arriba tard no el torna a posar al mapa
    handle_event(r, {"type": "vehicle_position", "trip_id": "5135X1R4", "lat": "41.7", "lon": "1.8", "ts": now_iso()})
    assert "5135X1R4" not in r.geo


def test_cancelled_train_leaves_the_map():
    r = FakeRedis()
    handle_event(r, {"type": "vehicle_position", "trip_id": "5135X9R11", "lat": "41.9", "lon": "2.8", "ts": now_iso()})
    handle_event(r, {"type": "trip_update", "trip_id": "5135X9R11", "status": "cancellat", "ts": now_iso()})
    assert "5135X9R11" not in r.geo
    assert r.published[-1][1]["train"]["status"] == "cancellat"


def test_ignores_alerts_and_old_events():
    r = FakeRedis()
    assert handle_event(r, {"type": "alert", "trip_id": "", "route": "R4", "text": "Obres", "ts": now_iso()}) is False
    assert handle_event(r, {"type": "trip_update", "trip_id": "5135X1R4", "status": "en_curs",
                            "delay_s": "60", "ts": now_iso(minutes_ago=30)}) is False
    assert r.hashes == {} and r.published == []
