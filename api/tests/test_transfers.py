"""Bloc 2 · Trajectes amb un transbord (RF-05): Girona -> Arenys de Mar canviant a El Clot.

La consulta SQL se substitueix per files falses; aquí es prova què se'n fa.
"""

from datetime import date, datetime

import pytest

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import TransferRow, TripRow
from app.services import trajectes as service

DAY = date(2026, 11, 23)
NOW = datetime(2026, 11, 23, 8, 0, tzinfo=service.MADRID)


def _s(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 3600 + m * 60


def _row(t1, dep1, arr_x, t2, dep_x, arr2, x="79009", x_name="Barcelona-El Clot-Aragó"):
    return TransferRow(
        leg1=TripRow(t1, DAY, "R11", "0069AA", "Barcelona-Sants", _s(dep1), _s(arr_x)),
        station_id=x,
        station_name=x_name,
        leg2=TripRow(t2, DAY, "R1", "7DBCEC", "Maçanet-Massanes", _s(dep_x), _s(arr2)),
    )


@pytest.fixture
def fake(monkeypatch):
    asked = {}
    rows = [
        _row("r11-0749", "07:49", "09:00", "r1-0915", "09:15", "10:02"),
        _row("r11-0816", "08:16", "09:28", "r1-0945", "09:45", "10:32"),
        _row("r11-0846", "08:46", "09:58", "r1-0945b", "10:01", "10:48"),
        _row("r11-0820", "08:20", "09:40", "r1-0945", "09:45", "10:32"),  # porta al mateix segon tren
    ]
    states = {"r11-0816": {"status": "en_curs", "delay_s": "960"}}  # +16: 1 min per agafar el de les 09:45

    async def find(origin, destination, day, after_s, min_change_s, max_wait_s, limit):
        asked.update(origin=origin, destination=destination, day=day, after=after_s,
                     min_change=min_change_s, max_wait=max_wait_s)
        return rows

    async def live(trip_ids):
        return {t: states[t] for t in trip_ids if t in states}

    monkeypatch.setattr(trajectes_repo, "find_transfers", find)
    monkeypatch.setattr(trajectes_repo, "live_states", live)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    return asked


def test_transfers_with_the_change_and_the_wait(client, fake):
    body = client.get("/trips/transfers", params={"from": "79300", "to": "79600"}).json()
    first = body[0]
    assert [leg["trip_id"] for leg in first["legs"]] == ["r11-0816", "r1-0945"]
    assert first["transfer"] == {"stop_id": "79009", "name": "Barcelona-El Clot-Aragó"}
    assert first["wait_min"] == 17 and first["departure"] == "08:16" and first["arrival"] == "10:32"
    assert first["duration_min"] == 136
    # Amb tres minuts mínims per canviar i com a molt una hora d'espera, des de fa mitja hora (els que van tard)
    assert fake == {"origin": "79300", "destination": "79600", "day": DAY, "after": _s("07:30"),
                    "min_change": 180, "max_wait": 3600}


def test_the_ones_that_have_left_and_duplicates_are_not_shown(client, fake):
    body = client.get("/trips/transfers", params={"from": "79300", "to": "79600"}).json()
    firsts = [o["legs"][0]["trip_id"] for o in body]
    assert "r11-0749" not in firsts   # ja ha marxat (són les 08:00)
    assert firsts.count("r11-0820") + firsts.count("r11-0816") == 1  # porten al mateix segon tren


def test_a_delay_puts_the_change_at_risk(client, fake):
    body = {o["legs"][0]["trip_id"]: o for o in client.get("/trips/transfers", params={"from": "79300", "to": "79600"}).json()}
    assert body["r11-0816"]["at_risk"] is True   # arriba +16 a les 09:44 i el segon surt a les 09:45
    assert body["r11-0846"]["at_risk"] is False


def test_transfers_another_day_from_an_hour(client, fake):
    client.get("/trips/transfers", params={"from": "79300", "to": "79600", "date": "2026-11-24", "after": "18:00"})
    assert fake["day"] == date(2026, 11, 24) and fake["after"] == _s("18:00")


def test_transfers_need_two_different_stations(client, fake):
    assert client.get("/trips/transfers", params={"from": "79300", "to": "79300"}).status_code == 422
