"""Proves del bloc 4: estadístiques de puntualitat a partir de les Time Series (RF-38).

Executa-les amb:  docker compose exec api pytest
"""

import asyncio
from datetime import date, datetime, time

from app.repositories import usuaris_repo
from app.services import usuaris as service

TODAY = date(2026, 11, 19)  # un dijous, després del canvi d'hora del 25 d'octubre


def _fake_series(monkeypatch, delay_for_day, hour=8):
    """Simula TS.RANGE ... AGGREGATION max per hores: un valor a l'hora del tren de cada dia."""
    calls = {}

    async def fake_range(trip_id, from_ms, to_ms):
        calls["trip"] = trip_id
        rows = []
        start = date.fromordinal(TODAY.toordinal() - 7 * service.STATS_WEEKS)
        for i in range(7 * service.STATS_WEEKS):
            day = date.fromordinal(start.toordinal() + i)
            minutes = delay_for_day(day)
            ts = int(datetime.combine(day, time(hour, 0), service.MADRID).timestamp() * 1000)
            if minutes is not None and from_ms <= ts <= to_ms:
                rows.append((ts, minutes * 60.0))
        return rows

    monkeypatch.setattr(usuaris_repo, "get_hourly_max_delays", fake_range)
    return calls


def test_stats_for_thursdays(monkeypatch):
    # Tard (10 min) els dijous de setmana parella, puntual (1 min) la resta
    _fake_series(monkeypatch, lambda d: 10 if d.weekday() == 3 and d.isocalendar().week % 2 == 0 else 1)
    stats = asyncio.run(service.get_train_stats("demo-R11-0805", today=TODAY))

    assert stats.weekday == 3
    assert [d.day for d in stats.days][-1] == date(2026, 11, 12)  # l'últim dijous abans d'avui
    assert all(d.day.weekday() == 3 for d in stats.days)
    assert len(stats.days) == service.STATS_WEEKS
    assert all(d.max_delay_min is not None for d in stats.days)  # cap dia perdut pel canvi d'hora
    assert stats.summary.late_ratio == 0.5
    assert stats.by_weekday[0].late_ratio == 0.0                 # els dilluns, sempre puntual


def test_late_night_train_counts_on_its_own_day(monkeypatch):
    # Un tren de les 23:00, després del canvi d'hora: ha de comptar el mateix dia, no l'endemà
    _fake_series(monkeypatch, lambda d: 9 if d == date(2026, 11, 12) else 0, hour=23)
    stats = asyncio.run(service.get_train_stats("demo", today=TODAY))
    assert stats.days[-1].day == date(2026, 11, 12)
    assert stats.days[-1].max_delay_min == 9
    assert stats.by_weekday[4].late_ratio == 0.0  # el divendres 13, res


def test_stats_without_history(monkeypatch):
    _fake_series(monkeypatch, lambda d: None)
    stats = asyncio.run(service.get_train_stats("no-existeix", weekday=0, today=TODAY))
    assert stats.summary.days_with_data == 0
    assert stats.summary.late_ratio is None
    assert all(d.max_delay_min is None for d in stats.days)


def test_stats_endpoint(client, monkeypatch):
    _fake_series(monkeypatch, lambda d: 7)
    body = client.get("/trains/demo-R11-0805/stats?weekday=0").json()
    assert body["weekday"] == 0
    assert body["late_threshold_min"] == 5
    assert body["summary"]["late_ratio"] == 1.0
    assert client.get("/trains/demo-R11-0805/stats?weekday=9").status_code == 422
