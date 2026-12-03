"""Proves de quan es pot dir "He pujat" o reportar un tren (sense Redis ni PostgreSQL).

Executa-les amb:  docker compose exec api pytest tests/test_boarding.py
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.main import app
from app.repositories import pg_repo, redis_repo, reports_repo
from app.repositories.reports_repo import TripSchedule
from app.services.reports import decide_boarding

MADRID = ZoneInfo("Europe/Madrid")
# Un dimecres a les 08:20 (hora d'aquí)
NOW = datetime(2026, 12, 2, 8, 20, tzinfo=MADRID)
H = 3600


def schedule(dep_h: float, arr_h: float, today=True, yesterday=False) -> TripSchedule:
    return TripSchedule(int(dep_h * H), int(arr_h * H), today, yesterday)


def utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_unknown_train():
    b = decide_boarding(NOW, None, {})
    assert not b.allowed and "no existeix" in b.reason


def test_running_by_timetable():
    assert decide_boarding(NOW, schedule(8, 9.5), {}).allowed  # surt a les 8:00, arriba a les 9:30


def test_fifteen_minutes_before_departure_is_ok():
    assert decide_boarding(NOW, schedule(8 + 35 / 60, 10), {}).allowed       # surt a les 8:35
    b = decide_boarding(NOW, schedule(9, 10), {})                              # surt a les 9:00
    assert not b.allowed and b.opens_at == "08:45" and "08:45" in b.reason


def test_already_arrived_today():
    b = decide_boarding(NOW, schedule(6, 7), {})  # va arribar a les 7:00 (+30 min de marge = 7:30)
    assert not b.allowed and "ja ha fet el recorregut" in b.reason


def test_delay_extends_the_window():
    late = {"status": "programat", "delay_s": "3600"}  # porta 1 h de retard: arribarà a les 8:00
    assert decide_boarding(NOW, schedule(6, 7), late).allowed


def test_not_running_today():
    b = decide_boarding(NOW, schedule(8, 9.5, today=False), {})  # p. ex. el tren de demà
    assert not b.allowed and b.reason == "Aquest tren no circula avui."


def test_after_midnight_train_from_yesterday():
    night = datetime(2026, 12, 2, 0, 20, tzinfo=MADRID)
    # Del servei d'ahir: surt a les 23:50 i arriba a les 24:40 (00:40 d'avui)
    assert decide_boarding(night, schedule(23 + 50 / 60, 24 + 40 / 60, today=False, yesterday=True), {}).allowed


def test_cancelled_and_finished_by_renfe():
    assert "cancel·lat" in decide_boarding(NOW, schedule(8, 9.5), {"status": "cancellat"}).reason
    assert "ja ha fet el recorregut" in decide_boarding(NOW, schedule(6, 7), {"status": "finalitzat"}).reason
    assert "ja ha arribat" in decide_boarding(NOW, None, {"status": "finalitzat"}).reason


def test_renfe_stopped_publishing_but_the_timetable_says_it_still_runs():
    """Renfe deixa de publicar alguns trens abans que arribin: el collector els dona per acabats."""
    assert decide_boarding(NOW, schedule(8, 9.5), {"status": "finalitzat"}).allowed


def test_renfe_says_it_is_running():
    fresh = {"status": "en_curs", "updated_at": utc(NOW - timedelta(minutes=2))}
    assert decide_boarding(NOW, schedule(5, 6), fresh).allowed  # encara que l'horari digui que ja hauria d'haver arribat


def test_old_live_data_does_not_count():
    stale = {"status": "en_curs", "updated_at": utc(NOW - timedelta(hours=1))}
    assert not decide_boarding(NOW, schedule(5, 6), stale).allowed


# --- Endpoints ------------------------------------------------------------------------

async def _noop():
    return None


async def _user():
    return CurrentUser(id=1, username="demo", role="viatger")


async def _not_running(trip_id, today, live=None):
    return None, {}  # no és a l'horari ni en directe


def _client(monkeypatch) -> TestClient:
    monkeypatch.setattr(pg_repo, "open_pool", _noop)
    monkeypatch.setattr(pg_repo, "close_pool", _noop)
    monkeypatch.setattr(redis_repo, "close", _noop)
    monkeypatch.setattr(reports_repo, "get_boarding_info", _not_running)
    app.dependency_overrides[current_user] = _user
    return TestClient(app)


def test_checkin_rejected_when_not_running(monkeypatch):
    saved = []

    async def fake_add(*args, **kwargs):
        saved.append(args)
        return False, 1, False

    monkeypatch.setattr(reports_repo, "add_checkin", fake_add)
    try:
        with _client(monkeypatch) as client:
            res = client.post("/trips/NO-EXISTEIX/checkin")
    finally:
        app.dependency_overrides.clear()
    assert res.status_code == 409
    assert "no existeix" in res.json()["detail"]
    assert saved == []  # no s'ha desat res


def test_report_rejected_before_spending_the_rate_limit(monkeypatch):
    counted = []

    async def fake_rate(user_id, max_reports):
        counted.append(user_id)
        return True

    monkeypatch.setattr(reports_repo, "check_rate_limit", fake_rate)
    try:
        with _client(monkeypatch) as client:
            res = client.post("/reports", json={"trip_id": "NO-EXISTEIX", "category": "ple"})
    finally:
        app.dependency_overrides.clear()
    assert res.status_code == 409
    assert counted == []  # no ha gastat cap dels 5 reports permesos
