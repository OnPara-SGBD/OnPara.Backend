"""Bloc 4 · Usuaris, reputació i històric: lògica de negoci.

Els endpoints de routers/usuaris.py criden aquestes funcions, i aquestes criden
repositories/usuaris_repo.py per llegir i escriure a Redis i PostgreSQL.

Sessions: en entrar, l'API retorna un token JWT signat amb JWT_SECRET. L'app
l'envia a cada petició a la capçalera "Authorization: Bearer <token>".
"""

from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from app.config import settings
from app.repositories import usuaris_repo
from app.repositories.usuaris_repo import UserRow

_hasher = PasswordHasher()  # Argon2id (RNF-09)
_ALGORITHM = "HS256"


class InvalidCredentials(Exception):
    """Usuari o contrasenya incorrectes."""


class InvalidToken(Exception):
    """El token no és vàlid o ha caducat."""


class BlockedUser(Exception):
    """L'usuari està bloquejat per un administrador (RF-41)."""


# --- Contrasenyes ---------------------------------------------------------------

def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


# --- Tokens ---------------------------------------------------------------------

def create_token(user_id: int, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(days=settings.jwt_expire_days)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=_ALGORITHM)


def user_id_from_token(token: str) -> int:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[_ALGORITHM])
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise InvalidToken from exc


# --- Registre i login (RF-01, RF-02) --------------------------------------------

async def register(username: str, password: str) -> tuple[UserRow, str]:
    """Crea l'usuari, li dona la reputació inicial i retorna (usuari, token).

    Llança usuaris_repo.UsernameTaken si el nom ja existeix.
    """
    user = await usuaris_repo.create_user(username, hash_password(password))
    await usuaris_repo.init_reputation(user.id)
    return user, create_token(user.id)


async def login(username: str, password: str) -> tuple[UserRow, str]:
    user = await usuaris_repo.get_user_by_username(username)
    if user is None or not verify_password(user.password_hash, password):
        raise InvalidCredentials
    if user.blocked:
        raise BlockedUser
    if _hasher.check_needs_rehash(user.password_hash):
        await usuaris_repo.update_password_hash(user.id, hash_password(password))
    return user, create_token(user.id)


async def user_from_token(token: str) -> UserRow:
    user = await usuaris_repo.get_user_by_id(user_id_from_token(token))
    if user is None:
        raise InvalidToken
    if user.blocked:
        raise BlockedUser
    return user
