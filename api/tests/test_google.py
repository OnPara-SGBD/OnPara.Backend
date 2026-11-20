"""Proves del bloc 4: entrar amb Google i amb el compte de demo.

No es parla amb Google: verify_google_token se substitueix per una funció de prova.
"""

import pytest

from app.config import settings
from app.services import usuaris as service

CREDENTIAL = "x" * 40  # el que donaria Google; aquí no es comprova


@pytest.fixture
def google(monkeypatch):
    """Google configurat i un token vàlid de l'usuari amb sub "g-123"."""
    monkeypatch.setattr(settings, "google_client_id", "client-id.apps.googleusercontent.com")
    identity = {"value": service.GoogleIdentity(sub="g-123", email="Oriol.Gàllard@gmail.com")}

    def fake_verify(credential):
        if identity["value"] is None:
            raise service.InvalidGoogleToken
        return identity["value"]

    monkeypatch.setattr(service, "verify_google_token", fake_verify)
    return identity


def test_providers(client, monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "")
    assert client.get("/auth/providers").json() == {"google_client_id": None, "demo": True}
    monkeypatch.setattr(settings, "google_client_id", "abc.apps.googleusercontent.com")
    assert client.get("/auth/providers").json()["google_client_id"] == "abc.apps.googleusercontent.com"


def test_google_not_configured(client, fake_users, monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "")
    assert client.post("/auth/google", json={"credential": CREDENTIAL}).status_code == 503


def test_first_google_login_asks_for_a_username(client, fake_users, google):
    fake_users.add("oriol.gallard", "x")  # la proposta ja està agafada: se li posa un número
    body = client.post("/auth/google", json={"credential": CREDENTIAL}).json()
    assert body == {"session": None, "needs_username": True, "suggestion": "oriol.gallard2"}

    body = client.post("/auth/google", json={"credential": CREDENTIAL, "username": "oriol"}).json()
    assert body["session"]["user"]["username"] == "oriol"
    user_id = body["session"]["user"]["id"]
    assert fake_users.reputation[user_id] == 0.5        # entra al rànquing com un usuari nou
    assert fake_users.rows[user_id].password_hash is None

    # La segona vegada entra directament, sense demanar àlies
    again = client.post("/auth/google", json={"credential": CREDENTIAL}).json()
    assert again["session"]["user"]["id"] == user_id
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {again['session']['access_token']}"})
    assert me.json()["username"] == "oriol"


def test_google_username_taken_and_invalid(client, fake_users, google):
    fake_users.add("jordi", "x")
    assert client.post("/auth/google", json={"credential": CREDENTIAL, "username": "jordi"}).status_code == 409
    assert client.post("/auth/google", json={"credential": CREDENTIAL, "username": "amb espai"}).status_code == 422
    google["value"] = None
    assert client.post("/auth/google", json={"credential": CREDENTIAL}).status_code == 401


def test_google_blocked_user(client, fake_users, google):
    client.post("/auth/google", json={"credential": CREDENTIAL, "username": "oriol"})
    row = fake_users.rows[1]
    fake_users.rows[1] = type(row)(row.id, row.username, row.password_hash, row.role, True)
    assert client.post("/auth/google", json={"credential": CREDENTIAL}).status_code == 403


def test_google_account_cannot_use_password_login(client, fake_users, google):
    client.post("/auth/google", json={"credential": CREDENTIAL, "username": "oriol"})
    assert client.post("/auth/login", json={"username": "oriol", "password": "qualsevol"}).status_code == 401


def test_suggest_username():
    assert service.suggest_username("Oriol.Gàllard+rodalies@gmail.com") == "oriol.gallardrodalies"
    assert service.suggest_username("ab@x.com") == "viatger"
    assert service.suggest_username(None) == "viatger"


def test_demo_login(client, fake_users, monkeypatch):
    fake_users.add("demo", "x")
    body = client.post("/auth/demo").json()
    assert body["user"]["username"] == "demo"
    monkeypatch.setattr(settings, "auth_demo_login", False)
    assert client.post("/auth/demo").status_code == 404


def test_verify_google_token_checks_signature_audience_and_issuer(monkeypatch):
    """Amb una clau RSA de prova en lloc de les de Google."""
    import time
    from types import SimpleNamespace

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(settings, "google_client_id", "la-nostra-app")
    monkeypatch.setattr(service._google_keys, "get_signing_key_from_jwt",
                        lambda token: SimpleNamespace(key=key.public_key()))

    def token(**changes):
        claims = {"iss": "https://accounts.google.com", "aud": "la-nostra-app", "sub": "g-9",
                  "email": "a@b.com", "email_verified": True, "exp": int(time.time()) + 600, **changes}
        return jwt.encode(claims, key, algorithm="RS256")

    assert service.verify_google_token(token()) == service.GoogleIdentity("g-9", "a@b.com")
    for bad in (token(aud="una-altra-app"), token(iss="https://dolent.com"),
                token(exp=int(time.time()) - 10), token(email_verified=False)):
        with pytest.raises(service.InvalidGoogleToken):
            service.verify_google_token(bad)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode({"iss": "accounts.google.com", "aud": "la-nostra-app", "sub": "g-9",
                         "exp": int(time.time()) + 600}, other_key, algorithm="RS256")
    with pytest.raises(service.InvalidGoogleToken):
        service.verify_google_token(forged)
