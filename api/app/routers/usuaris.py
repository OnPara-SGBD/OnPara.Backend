"""Bloc 4 · Usuaris, reputació i històric: endpoints de l'API.

Fets: POST /auth/register, POST /auth/login, GET /auth/me i GET /profile.
Previstos: GET /trains/{trip_id}/stats.
Cada endpoint crida el servei del bloc (app/services/usuaris.py).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.auth import CurrentUser, logged_in_user
from app.repositories.usuaris_repo import UsernameTaken, UserRow
from app.schemas.usuaris import (
    LoginIn,
    MovementOut,
    ProfileOut,
    RegisterIn,
    ReputationOut,
    SessionOut,
    StatsOut,
    UserOut,
)
from app.services import usuaris as service

router = APIRouter(tags=["Bloc 4 · Usuaris, reputació i històric"])


def _session(user: UserRow, token: str) -> SessionOut:
    return SessionOut(access_token=token, user=UserOut(id=user.id, username=user.username, role=user.role))


@router.post(
    "/auth/register",
    status_code=status.HTTP_201_CREATED,
    summary="Crear un compte (RF-01)",
    responses={409: {"description": "Aquest nom d'usuari ja existeix"}},
)
async def register(body: RegisterIn) -> SessionOut:
    try:
        user, token = await service.register(body.username, body.password)
    except UsernameTaken:
        raise HTTPException(status.HTTP_409_CONFLICT, "Aquest nom d'usuari ja existeix.") from None
    return _session(user, token)


@router.post(
    "/auth/login",
    summary="Iniciar sessió (RF-02)",
    responses={401: {"description": "Usuari o contrasenya incorrectes"}, 403: {"description": "Compte bloquejat"}},
)
async def login(body: LoginIn) -> SessionOut:
    try:
        user, token = await service.login(body.username, body.password)
    except service.InvalidCredentials:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Usuari o contrasenya incorrectes.") from None
    except service.BlockedUser:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Aquest compte està bloquejat.") from None
    return _session(user, token)


@router.get("/auth/me", summary="Qui ha iniciat la sessió")
async def me(user: Annotated[CurrentUser, Depends(logged_in_user)]) -> UserOut:
    return UserOut(id=user.id, username=user.username, role=user.role)


@router.get("/profile", summary="El meu perfil: reputació, estadístiques i darrers moviments (RF-23, RF-28)")
async def profile(user: Annotated[CurrentUser, Depends(logged_in_user)]) -> ProfileOut:
    stats, reputation, movements = await service.get_profile(user.id)
    return ProfileOut(
        user=UserOut(id=user.id, username=user.username, role=user.role),
        main_route=stats.main_route,
        reputation=ReputationOut(
            value=reputation,
            hits=stats.hits,
            evaluated=stats.evaluated,
            trusted=service.is_trusted(reputation, stats.evaluated),
        ),
        stats=StatsOut(reports=stats.reports, hits=stats.hits, gps_verified=stats.gps_verified),
        movements=[MovementOut(**vars(m)) for m in movements],
    )
