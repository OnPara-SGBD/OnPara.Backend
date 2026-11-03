"""Proves de GET /health sense necessitat d'engegar Redis ni PostgreSQL.

Executa-les amb:  docker compose exec api pytest
"""

from fastapi.testclient import TestClient

from app.main import app
from app.repositories import pg_repo, redis_repo


async def _yes() -> bool:
    return True


async def _fail() -> bool:
    raise ConnectionError("base de dades caiguda")


async def _noop() -> None:
    return None


def _client(monkeypatch, redis_ping, pg_ping) -> TestClient:
    monkeypatch.setattr(pg_repo, "open_pool", _noop)
    monkeypatch.setattr(pg_repo, "close_pool", _noop)
    monkeypatch.setattr(redis_repo, "close", _noop)
    monkeypatch.setattr(redis_repo, "ping", redis_ping)
    monkeypatch.setattr(pg_repo, "ping", pg_ping)
    return TestClient(app)


def test_health_ok(monkeypatch):
    with _client(monkeypatch, _yes, _yes) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"api": "ok", "redis": "ok", "postgres": "ok"}


def test_health_postgres_down(monkeypatch):
    with _client(monkeypatch, _yes, _fail) as client:
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["postgres"] == "error"
