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
