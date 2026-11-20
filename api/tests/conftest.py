"""Peces comunes de les proves: un client de l'API sense bases de dades reals."""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.repositories import pg_repo, redis_repo, usuaris_repo
from app.repositories.usuaris_repo import UsernameTaken, UserRow


async def _noop() -> None:
    return None


@pytest.fixture
def client(monkeypatch):
    """Client de l'API que no obre connexions a PostgreSQL ni a Redis."""
    monkeypatch.setattr(pg_repo, "open_pool", _noop)
    monkeypatch.setattr(pg_repo, "close_pool", _noop)
    monkeypatch.setattr(redis_repo, "close", _noop)
    with TestClient(app) as test_client:
        yield test_client


class FakeUsers:
    """Substitut en memòria de la taula users i de rep:ranking."""

    def __init__(self) -> None:
        self.rows: dict[int, UserRow] = {}
        self.reputation: dict[int, float] = {}
        self.google: dict[str, int] = {}  # google_sub -> id

    def add(self, username: str, password_hash: str, role: str = "viatger", blocked: bool = False) -> UserRow:
        row = UserRow(len(self.rows) + 1, username, password_hash, role, blocked)
        self.rows[row.id] = row
        return row

    async def create_user(self, username: str, password_hash: str) -> UserRow:
        if await self.get_user_by_username(username):
            raise UsernameTaken(username)
        return self.add(username, password_hash)

    async def get_user_by_username(self, username: str) -> UserRow | None:
        return next((r for r in self.rows.values() if r.username.lower() == username.lower()), None)

    async def get_user_by_id(self, user_id: int) -> UserRow | None:
        return self.rows.get(user_id)

    async def update_password_hash(self, user_id: int, password_hash: str) -> None:
        row = self.rows[user_id]
        self.rows[user_id] = UserRow(row.id, row.username, password_hash, row.role, row.blocked)

    async def get_user_by_google_sub(self, google_sub: str) -> UserRow | None:
        user_id = self.google.get(google_sub)
        return self.rows.get(user_id) if user_id else None

    async def create_google_user(self, username: str, google_sub: str) -> UserRow:
        if await self.get_user_by_username(username):
            raise UsernameTaken(username)
        row = self.add(username, None)
        self.google[google_sub] = row.id
        return row

    async def init_reputation(self, user_id: int) -> None:
        self.reputation.setdefault(user_id, usuaris_repo.NEW_USER_REPUTATION)


@pytest.fixture
def fake_users(monkeypatch) -> FakeUsers:
    fake = FakeUsers()
    for name in ("create_user", "get_user_by_username", "get_user_by_id", "update_password_hash", "init_reputation",
                 "get_user_by_google_sub", "create_google_user"):
        monkeypatch.setattr(usuaris_repo, name, getattr(fake, name))
    return fake
