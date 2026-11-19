"""Proves del bloc 2: cerca d'estacions, trens d'un trajecte i cartera.

Executa-les amb:  docker compose exec api pytest
"""

from datetime import date, datetime, timedelta

import pytest

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import TripRow
from app.services import trajectes as service

TODAY = date(2026, 11, 19)
NOW = datetime(2026, 11, 19, 8, 10, tzinfo=service.MADRID)  # dijous, 08:10


# --- Cerca d'estacions (RF-04) ---------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("Maçanet-Massanes", "macanet massanes"),
        ("  BARCELONA   Sants ", "barcelona sants"),
        ("Cerdanyola-Universitat", "cerdanyola universitat"),
        ("Sant Vicenç de Calders", "sant vicenc de calders"),
        ("Col·legi", "collegi"),
    ],
)
def test_normalize(text, expected):
    assert service.normalize(text) == expected


def test_station_query_tolerates_typos_and_partial_words():
    assert service.station_query("Barna Sants") == "(barna*|%barna%) (sants*|%sants%)"
    assert service.station_query("gi") == "(gi*)"                     # mentre escriu
    assert service.station_query("granollers") == "(granollers*|%granollers%|%%granollers%%)"


def test_station_query_ignores_symbols_and_single_letters():
    assert service.station_query("a") is None
    assert service.station_query("*%@") is None
    assert service.station_query("Sant Celoni (R2)") == "(sant*|%sant%) (celoni*|%celoni%) (r2*)"


def test_stations_endpoint(client, monkeypatch):
    seen = {}

    async def fake_search(query, limit):
        seen["query"] = query
        return [{"stop_id": "71801", "name": "Barcelona-Sants", "lines": "R11,R2"}]

    monkeypatch.setattr(trajectes_repo, "search_stations", fake_search)
    response = client.get("/stations", params={"q": "barna sants"})
    assert response.status_code == 200
    assert response.json() == [{"stop_id": "71801", "name": "Barcelona-Sants", "lines": ["R11", "R2"]}]
    assert seen["query"] == "(barna*|%barna%) (sants*|%sants%)"


def test_stations_endpoint_needs_text(client):
    assert client.get("/stations", params={"q": ""}).status_code == 422


# --- Trens d'un trajecte (RF-05) -------------------------------------------------

def test_hhmm_handles_gtfs_hours_after_midnight():
    assert service.hhmm(8 * 3600 + 5 * 60) == "08:05"
    assert service.hhmm(24 * 3600 + 40 * 60) == "00:40"


def test_at_moves_gtfs_hours_after_midnight_to_the_next_day():
    assert service.at(TODAY, 25 * 3600) == datetime(2026, 11, 20, 1, 0, tzinfo=service.MADRID)


def _row(trip_id, hhmm_from, hhmm_to, day=TODAY):
    def secs(value):
        h, m = map(int, value.split(":"))
        return h * 3600 + m * 60

    return TripRow(trip_id, day, "R11", "0069AA", "Barcelona-Sants", secs(hhmm_from), secs(hhmm_to))


@pytest.fixture
def fake_trips(monkeypatch):
    """Horari: 07:35, 08:05 (porta +7 min), 08:35 i 09:05 de Girona a Barcelona-Sants."""
    calls = []

    async def find(origin, destination, day, after_s, limit):
        calls.append((day, after_s))
        if day != TODAY:
            return []
        rows = [_row("t0735", "07:35", "08:54"), _row("t0805", "08:05", "09:24"),
                _row("t0835", "08:35", "09:54"), _row("t0905", "09:05", "10:26")]
        return [r for r in rows if r.departure_s >= after_s][:limit]

    async def live(trip_ids):
        return {"t0805": {"status": "en_curs", "delay_s": "420", "updated_at": "2026-11-19T07:09:40Z"}}

    async def remember(user_id, origin, destination):
        calls.append(("search", user_id, origin, destination))

    monkeypatch.setattr(trajectes_repo, "find_trips", find)
    monkeypatch.setattr(trajectes_repo, "live_states", live)
    monkeypatch.setattr(trajectes_repo, "add_recent_search", remember)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    return calls


def test_trips_from_now_keep_a_delayed_train_that_has_not_left(client, fake_trips, fake_users):
    fake_users.add("demo", "x")
    body = client.get("/trips", params={"from": "79300", "to": "71801"}).json()
    # 07:35 ja ha marxat; 08:05 havia de sortir fa 5 min però porta +7: encara hi ets a temps
    assert [t["trip_id"] for t in body] == ["t0805", "t0835", "t0905"]
    first = body[0]
    assert first["departure"] == "08:05" and first["arrival"] == "09:24" and first["duration_min"] == 79
    assert first["live"]["delay_s"] == 420
    assert body[1]["live"] is None
    # També es miren els trens de matinada del servei d'ahir (hores de més de 24:00)
    assert (TODAY - timedelta(days=1), 7 * 3600 + 40 * 60 + 24 * 3600) in fake_trips


def test_trips_are_remembered_for_the_user(client, fake_trips, fake_users):
    fake_users.add("demo", "x")
    client.get("/trips", params={"from": "79300", "to": "71801"})
    assert ("search", 1, "79300", "71801") in fake_trips


def test_trips_of_another_day_start_at_midnight(client, fake_trips, fake_users):
    fake_users.add("demo", "x")
    client.get("/trips", params={"from": "79300", "to": "71801", "date": "2026-11-20"})
    assert (date(2026, 11, 20), 0) in fake_trips


def test_visitors_can_search_trips_without_an_account(client, fake_trips, fake_users, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "auth_demo_fallback", False)
    response = client.get("/trips", params={"from": "79300", "to": "71801"})
    assert response.status_code == 200
    assert not [c for c in fake_trips if c[0] == "search"]  # sense usuari, no es recorda res


def test_trips_need_two_different_stations(client, fake_trips, fake_users):
    assert client.get("/trips", params={"from": "79300", "to": "79300"}).status_code == 422
    assert client.get("/trips", params={"from": "79300"}).status_code == 422
