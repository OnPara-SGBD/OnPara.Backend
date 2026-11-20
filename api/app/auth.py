"""Qui fa la petició: les dependències current_user i logged_in_user.

L'app envia el token de sessió a cada petició a la capçalera
"Authorization: Bearer <token>" (el token el dona POST /auth/login o /auth/register).

Com es fa servir en un endpoint:

    from typing import Annotated
    from fastapi import Depends
    from app.auth import CurrentUser, current_user

    @router.post("/tickets")
    async def add_ticket(user: Annotated[CurrentUser, Depends(current_user)]):
        ...  # user.id, user.username, user.role

- current_user: l'usuari de la sessió. Mentre AUTH_DEMO_FALLBACK sigui true
  (desenvolupament), una petició sense token es tracta com si la fes l'usuari
  "demo" de scripts/seed_demo.py, perquè es puguin provar els endpoints sense login.
- logged_in_user: igual, però sense reserva: sense token, error 401. És el que fa
  servir GET /auth/me per saber si de debò hi ha sessió.
- optional_user: l'usuari si hi ha token, o None (per a endpoints públics que
  marquen "jo", com el rànquing).
- admin_user: com logged_in_user, però només per a administradors (error 403).
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.repositories import usuaris_repo
from app.services import usuaris as usuaris_service

DEMO_USERNAME = "demo"

_bearer = HTTPBearer(auto_error=False)
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    role: str  # 'viatger' o 'admin'


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


async def _from_token(credentials: HTTPAuthorizationCredentials) -> CurrentUser:
    try:
        user = await usuaris_service.user_from_token(credentials.credentials)
    except usuaris_service.InvalidToken:
        raise _unauthorized("La sessió no és vàlida o ha caducat. Torna a entrar.") from None
    except usuaris_service.BlockedUser:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Aquest compte està bloquejat.") from None
    return CurrentUser(id=user.id, username=user.username, role=user.role)


async def logged_in_user(credentials: Bearer) -> CurrentUser:
    if credentials is None:
        raise _unauthorized("Cal iniciar sessió.")
    return await _from_token(credentials)


async def current_user(credentials: Bearer) -> CurrentUser:
    if credentials is not None:
        return await _from_token(credentials)
    if not settings.auth_demo_fallback:
        raise _unauthorized("Cal iniciar sessió.")
    demo = await usuaris_repo.get_user_by_username(DEMO_USERNAME)
    if demo is None:
        raise _unauthorized(
            "No hi ha sessió ni usuari de prova. Executa: docker compose exec api python scripts/seed_demo.py"
        )
    return CurrentUser(id=demo.id, username=demo.username, role=demo.role)


async def optional_user(credentials: Bearer) -> CurrentUser | None:
    return await _from_token(credentials) if credentials is not None else None


async def admin_user(user: Annotated[CurrentUser, Depends(logged_in_user)]) -> CurrentUser:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Només els administradors poden fer això.")
    return user

