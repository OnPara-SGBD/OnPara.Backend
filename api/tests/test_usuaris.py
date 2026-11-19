"""Proves del bloc 4: registre, login i sessió.

Executa-les amb:  docker compose exec api pytest
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app import auth
from app.config import settings
from app.services import usuaris as service


# --- Contrasenyes i tokens ------------------------------------------------------

def test_password_is_hashed_and_verified():
    hashed = service.hash_password("onpara123")
    assert hashed.startswith("$argon2id$")
    assert service.verify_password(hashed, "onpara123")
    assert not service.verify_password(hashed, "una-altra")


def test_token_gives_back_the_user_id():
    assert service.user_id_from_token(service.create_token(42)) == 42


def test_tampered_token_is_rejected():
    token = service.create_token(42)
    with pytest.raises(service.InvalidToken):
        service.user_id_from_token(token[:-2] + "xx")


def test_expired_token_is_rejected():
    long_ago = datetime.now(timezone.utc) - timedelta(days=settings.jwt_expire_days + 1)
    with pytest.raises(service.InvalidToken):
        service.user_id_from_token(service.create_token(42, now=long_ago))


# --- Endpoints ------------------------------------------------------------------

def test_register_login_and_me(client, fake_users):
    response = client.post("/auth/register", json={"username": "Oriol", "password": "onpara123"})
    assert response.status_code == 201
    session = response.json()
    assert session["user"] == {"id": 1, "username": "Oriol", "role": "viatger"}
    assert fake_users.reputation[1] == 0.5  # RF-23: un usuari nou comença a 0,5

    me = client.get("/auth/me", headers={"Authorization": f"Bearer {session['access_token']}"})
    assert me.status_code == 200
    assert me.json()["username"] == "Oriol"

    login = client.post("/auth/login", json={"username": "oriol", "password": "onpara123"})
    assert login.status_code == 200

    wrong = client.post("/auth/login", json={"username": "oriol", "password": "malament1"})
    assert wrong.status_code == 401


def test_username_is_unique_ignoring_case(client, fake_users):
    client.post("/auth/register", json={"username": "marta", "password": "onpara123"})
    again = client.post("/auth/register", json={"username": "MARTA", "password": "onpara123"})
    assert again.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"username": "pau", "password": "curta"},        # contrasenya de menys de 8
        {"username": "pa", "password": "onpara123"},     # nom de menys de 3
        {"username": "pau marc", "password": "onpara123"},  # espais no
    ],
)
def test_register_validates_input(client, fake_users, body):
    assert client.post("/auth/register", json=body).status_code == 422


def test_blocked_user_cannot_log_in(client, fake_users):
    fake_users.add("bloquejat", service.hash_password("onpara123"), blocked=True)
    response = client.post("/auth/login", json={"username": "bloquejat", "password": "onpara123"})
    assert response.status_code == 403


def test_me_needs_a_session(client, fake_users):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers={"Authorization": "Bearer no-val"}).status_code == 401


# --- current_user: la reserva de l'usuari demo -----------------------------------

def test_current_user_falls_back_to_demo_without_token(fake_users):
    fake_users.add("demo", service.hash_password("onpara123"))
    user = asyncio.run(auth.current_user(None))
    assert user.username == "demo"


def test_current_user_requires_token_when_fallback_is_off(fake_users, monkeypatch):
    fake_users.add("demo", service.hash_password("onpara123"))
    monkeypatch.setattr(settings, "auth_demo_fallback", False)
    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.current_user(None))
    assert error.value.status_code == 401


# --- Perfil i reputació ----------------------------------------------------------

def test_reputation_formula():
    assert service.reputation_formula(0, 0) == 0.5    # usuari nou
    assert service.reputation_formula(40, 48) == 0.82  # el del disseny
    assert service.reputation_formula(0, 10) < 0.1


def test_trusted_needs_good_reputation_and_enough_reports():
    assert service.is_trusted(0.82, 48)
    assert not service.is_trusted(0.82, 3)   # bona però amb molt pocs reports
    assert not service.is_trusted(0.6, 48)


@pytest.mark.parametrize(
    "reputation, evaluated, level",
    [
        (0.5, 0, "nou"),
        (0.8, 4, "nou"),          # pocs reports comprovats: encara és nou
        (0.17, 10, "poc_fiable"),
        (0.64, 12, "mitja"),
        (0.82, 48, "fiable"),
        (0.92, 48, "molt_fiable"),
        (0.92, 20, "fiable"),     # bona però no prou reports per a "molt fiable"
    ],
)
def test_reputation_level(reputation, evaluated, level):
    assert service.reputation_level(reputation, evaluated) == level


def test_next_level_counts_hits_in_a_row():
    assert service.next_level("fiable", 40, 48) == ("molt_fiable", 40)
    assert service.next_level("nou", 0, 0) == ("fiable", 10)
    assert service.next_level("molt_fiable", 45, 48) is None


def _fake_profile(monkeypatch, redis_value):
    from datetime import date

    from app.repositories import usuaris_repo

    saved = {}

    async def stats(user_id):
        return usuaris_repo.ProfileStats(reports=48, gps_verified=31, evaluated=48, hits=40, main_route="R11")

    async def get_rep(user_id):
        return redis_value

    async def set_rep(user_id, value):
        saved["value"] = value

    async def movements(user_id, limit=5):
        return [usuaris_repo.Movement(1, "Renfe ha confirmat el teu retard", date(2026, 11, 19), "R11", "08:05")]

    monkeypatch.setattr(usuaris_repo, "get_profile_stats", stats)
    monkeypatch.setattr(usuaris_repo, "get_reputation", get_rep)
    monkeypatch.setattr(usuaris_repo, "set_reputation", set_rep)
    monkeypatch.setattr(usuaris_repo, "get_movements", movements)

    async def rank(user_id):
        return (2, 7)

    monkeypatch.setattr(usuaris_repo, "get_rank", rank)
    return saved


def _login_demo(client, fake_users):
    fake_users.add("demo", service.hash_password("onpara123"))
    token = client.post("/auth/login", json={"username": "demo", "password": "onpara123"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_profile_reads_reputation_from_redis(client, fake_users, monkeypatch):
    saved = _fake_profile(monkeypatch, redis_value=0.9)
    body = client.get("/profile", headers=_login_demo(client, fake_users)).json()
    assert body["reputation"] == {
        "value": 0.9, "hits": 40, "evaluated": 48, "trusted": True,
        "level": "molt_fiable", "next_level": None, "hits_to_next": None,
    }
    assert body["rank"] == {"position": 2, "total": 7}
    assert body["stats"] == {"reports": 48, "hits": 40, "gps_verified": 31}
    assert body["main_route"] == "R11"
    assert body["movements"][0]["departure"] == "08:05"
    assert saved == {}  # el valor de Redis era vàlid: no es toca


@pytest.mark.parametrize("bad_value", [None, 9.0, -1.0])
def test_profile_repairs_missing_or_impossible_reputation(client, fake_users, monkeypatch, bad_value):
    saved = _fake_profile(monkeypatch, redis_value=bad_value)
    body = client.get("/profile", headers=_login_demo(client, fake_users)).json()
    assert body["reputation"]["value"] == 0.82  # recalculada des de PostgreSQL
    assert body["reputation"]["level"] == "fiable"
    assert body["reputation"]["next_level"] == "molt_fiable"
    assert body["reputation"]["hits_to_next"] == 40
    assert saved == {"value": 0.82}             # i corregida a Redis


def test_profile_needs_a_session(client, fake_users):
    assert client.get("/profile").status_code == 401
