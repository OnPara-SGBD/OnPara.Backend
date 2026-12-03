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
    live._station_locs.clear()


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


# --- Cap on va el tren (la fletxa del mapa) ---------------------------------------------------

def test_bearing_points_to_the_four_directions():
    assert live.bearing((41.0, 2.0), (41.1, 2.0)) == 0      # nord
    assert live.bearing((41.0, 2.0), (41.0, 2.1)) == 90     # est
    assert live.bearing((41.0, 2.0), (40.9, 2.0)) == 180    # sud
    assert live.bearing((41.0, 2.0), (41.0, 1.9)) == 270    # oest


def position(lat: str, lon: str, current_status: str = "IN_TRANSIT_TO") -> dict[str, str]:
    return {"type": "vehicle_position", "trip_id": "T1", "route": "R1", "lat": lat, "lon": lon,
            "status": "en_curs", "current_status": current_status, "ts": now_iso()}


def test_heading_points_to_the_next_stop():
    r = FakeRedis()
    r.hashes["station:79606"] = {"name": "Blanes", "loc": "2.7692697,41.6736157"}  # "lon,lat"
    r.hashes["train:T1"] = {"next_stop_id": "79606"}
    handle_event(r, position("41.60", "2.70"))                # al sud-oest de Blanes
    train = r.hashes["train:T1"]
    assert 30 < int(train["heading"]) < 60                     # cap al nord-est
    assert train["stop_status"] == "en_cami"
    assert r.published[-1][1]["train"]["heading"] == train["heading"]


def test_near_the_stop_heading_follows_the_movement():
    r = FakeRedis()
    r.hashes["station:S"] = {"name": "S", "loc": "2.0,41.0"}
    r.hashes["train:T1"] = {"next_stop_id": "S", "lat": "41.0", "lon": "1.995"}  # a uns 400 m a l'oest
    handle_event(r, position("41.0", "1.999", "INCOMING_AT"))  # ara a 80 m: no es mira la parada
    assert r.hashes["train:T1"]["heading"] == "90"             # s'ha mogut cap a l'est
    assert r.hashes["train:T1"]["stop_status"] == "arribant"


def test_real_movement_wins_over_the_straight_line_to_the_stop():
    r = FakeRedis()
    r.hashes["station:N"] = {"name": "N", "loc": "2.0,41.1"}      # la parada, al nord
    r.hashes["train:T1"] = {"next_stop_id": "N", "lat": "41.0", "lon": "2.0"}
    handle_event(r, position("41.0", "2.01"))                    # però ha anat 840 m cap a l'est (corba)
    assert r.hashes["train:T1"]["heading"] == "90"


def test_a_stopped_train_keeps_its_heading():
    r = FakeRedis()
    r.hashes["train:T1"] = {"lat": "41.0", "lon": "2.0", "heading": "135"}
    handle_event(r, position("41.0001", "2.0", "STOPPED_AT"))  # 11 m: el GPS balla, no s'ha mogut
    assert r.hashes["train:T1"]["heading"] == "135"
    assert r.hashes["train:T1"]["stop_status"] == "aturat"
