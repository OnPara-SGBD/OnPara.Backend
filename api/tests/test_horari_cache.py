"""Bloc 2 · Memòria cau de l'horari a Redis (cache-aside) i la comparació amb PostgreSQL."""

import asyncio
from datetime import date

import pytest

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import TripRow
from app.services import trajectes as service

DAY = date(2026, 11, 19)
ROWS = [
    TripRow("t0735", DAY, "R11", "0069AA", "Barcelona-Sants", 7 * 3600 + 35 * 60, 8 * 3600 + 54 * 60),
    TripRow("t0805", DAY, "R11", "0069AA", None, 8 * 3600 + 5 * 60, 9 * 3600 + 24 * 60),
]


class FakeRedis:
    def __init__(self):
        self.data, self.ttl = {}, {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key], self.ttl[key] = value, ex


@pytest.fixture
def cache(monkeypatch):
    fake = FakeRedis()
    fake.data["horari:versio"] = "abc123def456789"
    pg_calls = []

    async def pg(origin, destination, day):
        pg_calls.append((origin, destination, day))
        return ROWS

    monkeypatch.setattr(trajectes_repo, "redis", fake)
    monkeypatch.setattr(trajectes_repo, "day_trips_pg", pg)
    monkeypatch.setattr(trajectes_repo, "_version", {"value": "", "read_at": 0.0})
    return fake, pg_calls


def test_first_time_from_postgres_then_from_redis(cache):
    fake, pg_calls = cache
    first = asyncio.run(trajectes_repo.find_trips("79300", "71801", DAY, 0, 20))
    second = asyncio.run(trajectes_repo.find_trips("79300", "71801", DAY, 8 * 3600, 20))
    assert [r.trip_id for r in first] == ["t0735", "t0805"]
    assert [r.trip_id for r in second] == ["t0805"]   # el filtre per hora es fa sobre la memòria cau
    assert len(pg_calls) == 1                           # PostgreSQL només la primera vegada
    key = "cache:trips:abc123def456:79300:71801:2026-11-19"
    assert key in fake.data and fake.ttl[key] == 6 * 3600
    assert second[0] == ROWS[1]                         # torna exactament el mateix (dates incloses)


def test_a_new_timetable_does_not_use_the_old_cache(cache, monkeypatch):
    fake, pg_calls = cache
    asyncio.run(trajectes_repo.find_trips("79300", "71801", DAY, 0, 20))
    fake.data["horari:versio"] = "nova-versio-de-renfe"
    monkeypatch.setattr(trajectes_repo, "_version", {"value": "", "read_at": 0.0})  # ha passat el minut
    asyncio.run(trajectes_repo.find_trips("79300", "71801", DAY, 0, 20))
    assert len(pg_calls) == 2


def test_the_timing_says_where_the_timetable_came_from(cache):
    timing = []
    trajectes_repo.horari_timing.set(timing)
    asyncio.run(trajectes_repo.find_trips("79300", "71801", DAY, 0, 20))
    asyncio.run(trajectes_repo.find_trips("79300", "71801", DAY, 0, 20))
    assert [source for source, _ in timing] == ["postgres", "redis"]
    trajectes_repo.horari_timing.set(None)


def test_bench_is_only_for_admins(client, fake_users):
    fake_users.add("demo", "x")
    assert client.get("/trips/bench", params={"from": "79300", "to": "71801"}).status_code == 403


def test_bench_endpoint(client, monkeypatch, fake_users):
    fake_users.add("demo", "x", role="admin")
    async def bench(origin, destination, day, runs):
        assert runs == 5
        return 31.4567, 0.4321, 42

    monkeypatch.setattr(trajectes_repo, "bench_day_trips", bench)
    monkeypatch.setattr(service, "now_local", lambda: service.datetime(2026, 11, 19, 8, 10, tzinfo=service.MADRID))
    body = client.get("/trips/bench", params={"from": "79300", "to": "71801"}).json()
    assert body == {"postgres_ms": 31.46, "redis_ms": 0.432, "trains": 42, "runs": 5}
