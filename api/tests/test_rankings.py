"""Proves del bloc 4: rànquings (RF-29, RF-40), previsió de retard (RF-39) i moderació (RF-41).

Executa-les amb:  docker compose exec api pytest
"""

import asyncio
from datetime import date, datetime, time

import pytest

from app.repositories import usuaris_repo
from app.repositories.usuaris_repo import TripInfo, UserSummary
from app.services import usuaris as service
from app.services.usuaris import WeekdaySummary

TODAY = date(2026, 11, 19)


def _hourly(delays_by_day: dict[date, int], hour: int = 8) -> list[tuple[int, float]]:
    """Com ho retorna TS.MRANGE ... AGGREGATION max 3600000: una hora per dia, en segons."""
    return [
        (int(datetime.combine(day, time(hour, 0), service.MADRID).timestamp() * 1000), minutes * 60.0)
        for day, minutes in sorted(delays_by_day.items())
    ]


def _days(n: int) -> list[date]:
    return [date.fromordinal(TODAY.toordinal() - i) for i in range(1, n + 1)]


# --- Rànquing de trens (RF-40) ---

def test_train_ranking_orders_by_how_often_they_are_late(monkeypatch):
    series = {
        "sovint-tard": _hourly({d: 8 if i % 2 else 1 for i, d in enumerate(_days(10))}),   # 50 % tard
        "sempre-puntual": _hourly({d: 1 for d in _days(10)}),                            # 0 %
        "poc-historic": _hourly({d: 20 for d in _days(2)}),                              # 2 dies: no entra
        "molt-tard": _hourly({d: 12 for d in _days(10)}, hour=23),                       # 100 %
    }

    async def fake_mrange(from_ms, to_ms, route=None):
        return series

    async def fake_info(trip_ids):
        return {"molt-tard": TripInfo("R11", "23:05", "Girona", "Barcelona-Sants")}

    monkeypatch.setattr(usuaris_repo, "get_all_hourly_max_delays", fake_mrange)
    monkeypatch.setattr(usuaris_repo, "get_trips_info", fake_info)

    trains = asyncio.run(service.get_train_ranking(days=30, today=TODAY))
    assert [t.trip_id for t in trains] == ["molt-tard", "sovint-tard", "sempre-puntual"]
    assert trains[0].late_ratio == 1.0 and trains[0].max_delay_min == 12
    assert trains[0].days_with_data == 10      # el tren de les 23 h compta el seu dia, no l'endemà
    assert trains[0].info.departure == "23:05"
    assert trains[1].late_ratio == 0.5
    assert trains[2].info is None              # sense horari a PostgreSQL: surt igualment


def test_train_ranking_endpoint(client, monkeypatch):
    async def fake_ranking(days, limit, route):
        assert (days, limit, route) == (30, 10, "R11")
        return [service.LateTrain("demo-R11-0805", TripInfo("R11", "08:05", "Girona", "Barcelona-Sants"),
                                  30, 0.3, 4.3, 15)]

    monkeypatch.setattr(service, "get_train_ranking", fake_ranking)
    body = client.get("/ranking/trains?route=R11").json()
    assert body["trains"][0]["departure"] == "08:05"
    assert body["trains"][0]["late_ratio"] == 0.3
    assert client.get("/ranking/trains?days=3").status_code == 422  # mínim 7 dies


# --- Rànquing de viatgers (RF-29) ---

def _summary(user_id, username, evaluated=12, hits=11, role="viatger", blocked=False):
    return UserSummary(user_id, username, role, blocked, evaluated, evaluated, hits)


def _fake_ranking(monkeypatch, top, my_rank=None, my_score=None):
    users = {1: _summary(1, "jordi"), 2: _summary(2, "demo", 48, 40), 9: _summary(9, "oriol", 2, 1)}

    async def fake_top(limit):
        return top[:limit], 8

    async def fake_rank(user_id):
        return my_rank

    async def fake_reputation(user_id):
        return my_score

    async def fake_summaries(ids):
        return {i: users[i] for i in ids if i in users}

    monkeypatch.setattr(usuaris_repo, "get_top_reputations", fake_top)
    monkeypatch.setattr(usuaris_repo, "get_rank", fake_rank)
    monkeypatch.setattr(usuaris_repo, "get_reputation", fake_reputation)
    monkeypatch.setattr(usuaris_repo, "get_user_summaries", fake_summaries)


def test_user_ranking_with_my_position(monkeypatch):
    _fake_ranking(monkeypatch, [(1, 0.92), (99, 0.85), (2, 0.82)], my_rank=(7, 8), my_score=0.5)
    ranking = asyncio.run(service.get_user_ranking(limit=3, me_id=9))
    assert [(u.position, u.username, u.level) for u in ranking.top] == [(1, "jordi", "fiable"), (3, "demo", "fiable")]
    assert ranking.me.position == 7 and ranking.me.level == "nou"   # 99 ja no existeix: se salta
    assert ranking.total == 8


def test_user_ranking_endpoint_without_session(client, monkeypatch):
    _fake_ranking(monkeypatch, [(1, 0.92)])
    body = client.get("/ranking/users").json()
    assert body["top"][0]["username"] == "jordi"
    assert body["me"] is None


# --- Previsió de retard (RF-39) ---

HISTORY = WeekdaySummary(weekday=3, days_with_data=8, late_ratio=0.5, avg_delay_min=6.0)
NO_HISTORY = WeekdaySummary(weekday=3, days_with_data=0, late_ratio=None, avg_delay_min=None)


def test_forecast_with_renfe_reports_and_history():
    f = service.forecast_delay(official_min=8, reports=[(10, 0.9), (12, 0.8)], history=HISTORY)
    # (8·3 + 10,94·1,7 + 6·1) / 5,7
    assert f.expected_delay_min == 9
    assert f.confidence == "alta"
    assert f.late_probability == round((0.9 * 4.7 + 0.5 * 1) / 5.7, 2)
    assert f.reports_count == 2


def test_forecast_only_from_history():
    f = service.forecast_delay(official_min=None, reports=[], history=HISTORY)
    assert (f.expected_delay_min, f.late_probability, f.confidence) == (6, 0.5, "mitjana")


def test_forecast_without_data():
    f = service.forecast_delay(official_min=None, reports=[], history=NO_HISTORY)
    assert f.expected_delay_min is None and f.late_probability is None and f.confidence is None


def test_forecast_early_train_counts_as_on_time():
    f = service.forecast_delay(official_min=-2, reports=[], history=NO_HISTORY)
    assert f.expected_delay_min == 0
    assert f.late_probability == pytest.approx(0.1)


def test_forecast_cancelled_train():
    f = service.forecast_delay(official_min=None, reports=[], history=HISTORY, cancelled=True)
    assert f.cancelled and f.expected_delay_min is None


def test_forecast_reads_reports_by_reputation_and_gps(monkeypatch):
    async def fake_train(trip_id):
        return usuaris_repo.LiveTrain("en_curs", 420)

    async def fake_reports(trip_id, since_ms):
        return [
            usuaris_repo.RecentReport("retard", 10, True, 0.9),   # pes 1,8
            usuaris_repo.RecentReport("puntual", None, False, 0.2),
            usuaris_repo.RecentReport("ple", None, True, 0.9),    # no diu res del retard
        ]

    async def fake_stats(trip_id, weekday=None, today=None):
        return service.TrainStats(3, [], NO_HISTORY, [])

    monkeypatch.setattr(usuaris_repo, "get_live_train", fake_train)
    monkeypatch.setattr(usuaris_repo, "get_recent_reports", fake_reports)
    monkeypatch.setattr(service, "get_train_stats", fake_stats)
    f = asyncio.run(service.get_forecast("demo-R11-0805", now=datetime(2026, 11, 19, 8, 20, tzinfo=service.MADRID)))
    assert f.official_min == 7
    assert f.reports_count == 2
    assert f.reports_min == 9.0   # (10·1,8 + 0·0,2) / 2


# --- Moderació (RF-41) ---

def _login(client, fake_users, username, role="viatger"):
    fake_users.add(username, service.hash_password("onpara123"), role=role)
    token = client.post("/auth/login", json={"username": username, "password": "onpara123"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_moderation_is_only_for_admins(client, fake_users):
    assert client.get("/admin/reports").status_code == 401
    assert client.get("/admin/reports", headers=_login(client, fake_users, "jordi")).status_code == 403
    assert client.delete("/admin/reports/1", headers=_login(client, fake_users, "marta")).status_code == 403


def test_admin_blocks_and_unblocks_a_user(client, fake_users, monkeypatch):
    admin = _login(client, fake_users, "admin", role="admin")
    jordi = fake_users.add("jordi", "x")
    ranking = {jordi.id: 0.9}

    async def fake_set_blocked(user_id, blocked):
        fake_users.rows[user_id] = usuaris_repo.UserRow(user_id, "jordi", "x", "viatger", blocked)

    async def fake_summaries(ids):
        return {i: _summary(i, "jordi", 10, 9, blocked=fake_users.rows[i].blocked) for i in ids}

    async def fake_remove(user_id):
        ranking.pop(user_id, None)

    async def fake_set_reputation(user_id, value):
        ranking[user_id] = value

    monkeypatch.setattr(usuaris_repo, "set_blocked", fake_set_blocked)
    monkeypatch.setattr(usuaris_repo, "get_user_summaries", fake_summaries)
    monkeypatch.setattr(usuaris_repo, "remove_from_ranking", fake_remove)
    monkeypatch.setattr(usuaris_repo, "set_reputation", fake_set_reputation)

    assert client.post(f"/admin/users/{jordi.id}/block", headers=admin).json()["blocked"] is True
    assert ranking == {}                                        # fora del rànquing
    assert client.post("/auth/login", json={"username": "jordi", "password": "x"}).status_code in (401, 403)

    body = client.delete(f"/admin/users/{jordi.id}/block", headers=admin).json()
    assert body["blocked"] is False
    assert ranking == {jordi.id: service.reputation_formula(9, 10)}  # torna amb la reputació recalculada


def test_admin_cannot_block_an_admin(client, fake_users):
    admin = _login(client, fake_users, "admin", role="admin")
    other = fake_users.add("admin2", "x", role="admin")
    assert client.post(f"/admin/users/{other.id}/block", headers=admin).status_code == 400
    assert client.post("/admin/users/999/block", headers=admin).status_code == 404


def test_remove_missing_report(client, fake_users, monkeypatch):
    async def fake_remove(report_id):
        return None

    monkeypatch.setattr(usuaris_repo, "remove_report", fake_remove)
    admin = _login(client, fake_users, "admin", role="admin")
    assert client.delete("/admin/reports/12345", headers=admin).status_code == 404
