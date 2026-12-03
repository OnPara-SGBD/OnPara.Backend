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
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    train = {**TRAIN, "updated_at": now}

    async def fake_all():
        return [train, {**train, "trip_id": "5135X1R4", "route": "R4"}, {**train, "trip_id": "5135X2R4", "route": "R4", "lat": ""}]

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


# --- Estacions, propers trens i trajecte d'un tren --------------------------------------

def row(trip_id, time_s, seq=5, **kw):
    base = dict(trip_id=trip_id, route="R11", route_color="0069AA", headsign="Portbou", origin="Barcelona-Sants",
                first_s=time_s - 3600, time_s=time_s, stop_sequence=seq, ends_here=False)
    return directe_repo.ArrivalRow(**{**base, **kw})


NOW = 19 * 3600  # 19:00


def test_arrivals_with_delay_and_without_renfe():
    rows = [row("A", NOW + 600), row("B", NOW + 300), row("C", NOW - 1800)]
    states = {"A": {"status": "en_curs", "delay_s": "420", "next_stop_id": "X"}}
    out = service.pick_arrivals(rows, states, {("A", "X"): (3, NOW + 60)}, NOW)
    assert [a.trip_id for a in out] == ["B", "A"]      # C: sense Renfe i ja ha passat l'hora
    a = out[1]
    assert (a.scheduled, a.expected, a.minutes, a.delay_s) == ("19:10", "19:17", 17, 420)
    assert out[0].expected is None and out[0].status is None   # B: encara no ha sortit


def test_a_train_that_already_passed_or_finished_is_not_shown():
    rows = [row("A", NOW + 120, seq=5), row("F", NOW + 600)]
    states = {"A": {"status": "en_curs", "delay_s": "0", "next_stop_id": "Y"}, "F": {"status": "finalitzat"}}
    assert service.pick_arrivals(rows, states, {("A", "Y"): (6, NOW + 240)}, NOW) == []


def test_a_train_waiting_at_the_origin_is_still_coming():
    """Renfe posa la propera parada (la 2a) a un tren que espera a l'origen (la 1a) per sortir d'aquí 40 min."""
    rows = [row("W", NOW + 2400, seq=1, first_s=NOW + 2400)]
    states = {"W": {"status": "en_curs", "delay_s": "0", "next_stop_id": "N"}}
    out = service.pick_arrivals(rows, states, {("W", "N"): (2, NOW + 2700)}, NOW)
    assert [(a.trip_id, a.minutes) for a in out] == [("W", 40)]


def test_late_train_is_never_expected_before_it_can_arrive():
    """Renfe diu 0 min, però el tren encara no és a la parada on havia de ser fa una hora."""
    rows = [row("L", NOW - 1200, seq=6)]
    states = {"L": {"status": "en_curs", "delay_s": "0", "next_stop_id": "S"}}
    out = service.pick_arrivals(rows, states, {("L", "S"): (2, NOW - 3600)}, NOW)
    assert (out[0].delay_s, out[0].expected, out[0].minutes) == (3600, "19:40", 40)


def test_map_stations_and_arrivals_endpoints(client, monkeypatch):
    async def fake_stations():
        return [("79300", "Girona", "R11,RG1,R2N", "2.8169,41.9793"), ("78505", "Aguilar", "RL4", "bad")]

    async def fake_station(stop_id):
        return {"name": "Girona", "lines": "R11,RG1"} if stop_id == "79300" else {}

    async def fake_rows(stop_id, day, from_s, to_s):
        return [row("A", from_s + 3600 + 600)]

    async def fake_states(trip_ids):
        return {}

    async def fake_seqs(pairs):
        return {}

    monkeypatch.setattr(directe_repo, "map_stations", fake_stations)
    monkeypatch.setattr(directe_repo, "get_station", fake_station)
    monkeypatch.setattr(directe_repo, "station_arrivals", fake_rows)
    monkeypatch.setattr(directe_repo, "live_states", fake_states)
    monkeypatch.setattr(directe_repo, "stop_sequences", fake_seqs)
    stations = client.get("/map/stations").json()
    assert stations == [{"stop_id": "79300", "name": "Girona", "lat": 41.9793, "lon": 2.8169, "lines": ["R11", "R2N", "RG1"]}]
    body = client.get("/map/stations/79300/arrivals").json()
    assert body["name"] == "Girona" and [a["trip_id"] for a in body["arrivals"]] == ["A"]
    assert client.get("/map/stations/no-existeix/arrivals").status_code == 404


def test_train_path_marks_passed_and_next_stops(client, monkeypatch):
    async def fake_path(trip_id):
        if trip_id != "T":
            return None, [], []
        stops = [("1", "Sants", 41.37, 2.14, 0), ("2", "Gràcia", 41.39, 2.16, 600), ("3", "Clot", 41.40, 2.18, 10**6)]
        return ("R11", "0069AA", "Portbou"), stops, [(41.37, 2.14), (41.40, 2.18)]

    async def fake_live(trip_id):
        return {"status": "en_curs", "delay_s": "120", "next_stop_id": "3"}

    monkeypatch.setattr(directe_repo, "trip_path", fake_path)
    monkeypatch.setattr(directe_repo, "get_train", fake_live)
    body = client.get("/map/trains/T/path").json()
    assert [(s["name"], s["passed"], s["is_next"]) for s in body["stops"]] == [
        ("Sants", True, False), ("Gràcia", True, False), ("Clot", False, True)]
    assert body["delay_s"] == 120 and body["route_color"] == "#0069AA" and len(body["shape"]) == 2
    assert client.get("/map/trains/X/path").status_code == 404


def test_departure_at_is_today_plus_delay():
    now = datetime(2026, 12, 3, 18, 0, tzinfo=service.MADRID)
    assert service.departure_at(19 * 3600, 300, now) == datetime(2026, 12, 3, 19, 5, tzinfo=service.MADRID)
    assert service.departure_at(None, 300, now) is None


def test_train_path_of_a_train_still_waiting_at_the_origin(client, monkeypatch):
    async def fake_path(trip_id):
        stops = [("1", "Sants", 41.37, 2.14, 10**5 - 10), ("2", "Gràcia", 41.39, 2.16, 10**5)]  # surt a les 27:46
        return ("R11", "0069AA", "Portbou"), stops, []

    async def fake_live(trip_id):
        return {"status": "en_curs", "delay_s": "0", "next_stop_id": "2"}

    monkeypatch.setattr(directe_repo, "trip_path", fake_path)
    monkeypatch.setattr(directe_repo, "get_train", fake_live)
    body = client.get("/map/trains/T/path").json()
    assert [(s["passed"], s["is_next"]) for s in body["stops"]] == [(False, True), (False, False)]
    assert body["shape"] == [[41.37, 2.14], [41.39, 2.16]]   # sense traçat: de parada a parada


def test_clip_shape_keeps_only_the_part_of_the_trip():
    line = [(41.0, 2.0 + i / 100) for i in range(10)]          # tota la línia, d'oest a est
    assert service.clip_shape(line, (41.0, 2.03), (41.0, 2.06)) == line[3:7]
    assert service.clip_shape(line, (41.0, 2.06), (41.0, 2.03)) == line[3:7][::-1]   # tren en sentit contrari


def test_map_hides_trains_renfe_stopped_talking_about(client, monkeypatch):
    fresh = (datetime.now(timezone.utc) - timedelta(seconds=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")

    async def fake_all():
        return [{**TRAIN, "updated_at": fresh}, {**TRAIN, "trip_id": "5135X9R1", "updated_at": stale}]

    monkeypatch.setattr(directe_repo, "get_map_trains", fake_all)
    monkeypatch.setattr(directe_repo, "get_trip_info", fake_info)
    assert [t["trip_id"] for t in client.get("/map/trains").json()] == ["5135X25671R1"]
