"""Proves del bloc 1 (Renfe en directe i mapa) sense Redis ni PostgreSQL.

Executa-les amb:  docker compose exec api pytest tests/test_directe.py
"""

import json
from datetime import datetime, timedelta, timezone

from app.repositories import directe_repo
from app.services import directe as service

TRAIN = {
    "trip_id": "5135X25671R1", "route": "R1", "status": "en_curs", "delay_s": "780",
    "next_stop_id": "79605", "next_stop_name": "Malgrat de Mar", "lat": "41.62999", "lon": "2.716",
    "updated_at": "2026-12-02T19:28:22Z",
}


async def fake_info(trip_ids):
    return {"5135X25671R1": ("Maçanet-Massanes", "7DBCEC")}


def test_get_train(client, monkeypatch):
    async def fake_get(trip_id):
        return TRAIN if trip_id == "5135X25671R1" else {}

    monkeypatch.setattr(directe_repo, "get_train", fake_get)
    monkeypatch.setattr(directe_repo, "get_trip_info", fake_info)
    res = client.get("/trains/5135X25671R1")
    assert res.status_code == 200
    body = res.json()
    assert (body["delay_s"], body["lat"], body["next_stop_name"]) == (780, 41.62999, "Malgrat de Mar")
    assert body["age_s"] >= 0
    assert (body["headsign"], body["route_color"]) == ("Maçanet-Massanes", "#7DBCEC")
    assert client.get("/trains/no-existeix").status_code == 404


def test_age_is_seconds_since_renfe():
    now = datetime(2026, 12, 2, 19, 28, 42, tzinfo=timezone.utc)
    assert service.age_s("2026-12-02T19:28:22Z", now) == 20
    assert service.age_s(None, now) is None


def test_map_trains_filters_by_line(client, monkeypatch):
    async def fake_all():
        return [TRAIN, {**TRAIN, "trip_id": "5135X1R4", "route": "R4"}, {**TRAIN, "trip_id": "5135X2R4", "route": "R4", "lat": ""}]

    monkeypatch.setattr(directe_repo, "get_map_trains", fake_all)
    monkeypatch.setattr(directe_repo, "get_trip_info", fake_info)
    assert [t["trip_id"] for t in client.get("/map/trains").json()] == ["5135X25671R1", "5135X1R4"]  # sense posició, fora
    assert [t["trip_id"] for t in client.get("/map/trains?route=r4").json()] == ["5135X1R4"]


def test_simplify_keeps_ends_and_drops_close_points():
    points = [(41.0, 2.0), (41.0001, 2.0), (41.0002, 2.0), (41.01, 2.0), (41.0101, 2.0)]
    assert service.simplify(points, min_m=100) == [(41.0, 2.0), (41.01, 2.0), (41.0101, 2.0)]


def test_build_lines_merges_both_directions_but_keeps_branches():
    rows = [
        ("R2", "26A741", "FFFFFF", "Sant Vicenç - Granollers", "anada", 41.30, 1.80),
        ("R2", "26A741", "FFFFFF", None, "anada", 41.60, 2.30),
        ("R2", "26A741", "FFFFFF", None, "tornada", 41.60, 2.30),
        ("R2", "26A741", "FFFFFF", None, "tornada", 41.30, 1.80),
        ("R2", "26A741", "FFFFFF", None, "branca", 41.30, 1.80),
        ("R2", "26A741", "FFFFFF", None, "branca", 41.50, 2.10),
    ]
    [line] = service.build_lines(rows)
    assert (line.route, line.color, line.name) == ("R2", "#26A741", "Sant Vicenç - Granollers")
    assert len(line.paths) == 2  # anada i tornada, un sol traçat; la branca, a part


def test_map_lines_uses_the_cache(client, monkeypatch):
    cached = json.dumps([{"route": "R1", "color": "#7DBCEC", "text_color": "#FFFFFF", "name": None,
                          "paths": [[[41.0, 2.0], [41.1, 2.1]]]}])
    calls = []

    async def fake_version():
        return "abc"

    async def fake_cached(version):
        return cached

    async def fake_shapes():
        calls.append("postgres")
        return []

    monkeypatch.setattr(directe_repo, "horari_version", fake_version)
    monkeypatch.setattr(directe_repo, "get_cached_lines", fake_cached)
    monkeypatch.setattr(directe_repo, "get_line_shapes", fake_shapes)
    res = client.get("/map/lines")
    assert res.status_code == 200 and res.json()[0]["route"] == "R1"
    assert calls == []  # amb la memòria cau, PostgreSQL ni es toca


def test_map_lines_fills_the_cache_from_postgres(client, monkeypatch):
    saved = {}

    async def fake_version():
        return "abc"

    async def fake_cached(version):
        return None

    async def fake_shapes():
        return [("R1", "7DBCEC", "FFFFFF", None, "s1", 41.0, 2.0), ("R1", "7DBCEC", "FFFFFF", None, "s1", 41.1, 2.1)]

    async def fake_save(version, payload):
        saved[version] = json.loads(payload)

    monkeypatch.setattr(directe_repo, "horari_version", fake_version)
    monkeypatch.setattr(directe_repo, "get_cached_lines", fake_cached)
    monkeypatch.setattr(directe_repo, "get_line_shapes", fake_shapes)
    monkeypatch.setattr(directe_repo, "save_cached_lines", fake_save)
    assert client.get("/map/lines").json()[0]["paths"] == [[[41.0, 2.0], [41.1, 2.1]]]
    assert saved["abc"][0]["route"] == "R1"


def test_old_data_still_answers():
    """Si Renfe calla, l'API continua donant l'última dada amb la seva antiguitat (RNF-06)."""
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    train = service.train_out({**TRAIN, "updated_at": old})
    assert train.delay_s == 780 and train.age_s >= 600
