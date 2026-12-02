# Tests del worker de notificacions (docker compose exec ingest pytest tests/test_notifier.py)

import json

from workers.notifier import handle_event


class FakeRedis:
    def __init__(self, hashes=None):
        self.hashes = hashes or {}
        self.published = []

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))
        return 1


def test_publishes_on_delay_change():
    r = FakeRedis({"train:demo-R11-0805": {"route": "R11", "next_stop_name": "Caldes"}})
    last_seen = {}

    sent = handle_event(
        r,
        {
            "type": "trip_update",
            "trip_id": "demo-R11-0805",
            "route": "R11",
            "delay_s": "420",
            "status": "en_curs",
            "ts": "2026-11-21T08:00:00Z",
        },
        last_seen,
    )

    assert sent is True
    assert len(r.published) == 1
    channel, payload = r.published[0]
    assert channel == "trip:demo-R11-0805"
    assert payload["type"] == "estat"
    assert payload["train"]["delay_s"] == "420"
    assert payload["train"]["next_stop_name"] == "Caldes"


def test_ignores_duplicate_delay_and_status():
    r = FakeRedis()
    last_seen = {}
    event = {
        "type": "trip_update",
        "trip_id": "demo-R11-0805",
        "delay_s": "420",
        "status": "en_curs",
    }

    assert handle_event(r, event, last_seen) is True
    assert handle_event(r, event, last_seen) is False
    assert len(r.published) == 1


def test_publishes_on_cancellation():
    r = FakeRedis()
    last_seen = {"demo-R11-0805": ("420", "en_curs")}

    sent = handle_event(
        r,
        {
            "type": "trip_update",
            "trip_id": "demo-R11-0805",
            "delay_s": "420",
            "status": "cancellat",
            "ts": "2026-11-21T08:05:00Z",
        },
        last_seen,
    )

    assert sent is True
    assert r.published[0][1]["train"]["status"] == "cancellat"


def test_ignores_vehicle_position_and_empty_trip():
    r = FakeRedis()
    last_seen = {}

    assert handle_event(r, {"type": "vehicle_position", "trip_id": "demo-R11-0805", "status": "en_curs"}, last_seen) is False
    assert handle_event(r, {"type": "alert", "trip_id": "", "text": "Obres R11"}, last_seen) is False
    assert r.published == []


def test_publishes_trip_alert():
    r = FakeRedis()
    last_seen = {}

    sent = handle_event(
        r,
        {"type": "alert", "trip_id": "demo-R11-0805", "text": "Avaria d'instal·lacions a Sils"},
        last_seen,
    )

    assert sent is True
    assert r.published == [
        ("trip:demo-R11-0805", {"type": "alert", "trip_id": "demo-R11-0805", "text": "Avaria d'instal·lacions a Sils"}),
    ]
