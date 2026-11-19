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
    RankOut,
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


@router.get("/profile", summary="El meu perfil: reputació, nivell, rànquing i darrers moviments (RF-23, RF-27, RF-28)")
async def profile(user: Annotated[CurrentUser, Depends(logged_in_user)]) -> ProfileOut:
    p = await service.get_profile(user.id)
    next_level, hits_to_next = p.next_level or (None, None)
    return ProfileOut(
        user=UserOut(id=user.id, username=user.username, role=user.role),
        main_route=p.stats.main_route,
        reputation=ReputationOut(
            value=p.reputation,
            hits=p.stats.hits,
            evaluated=p.stats.evaluated,
            trusted=p.level in ("fiable", "molt_fiable"),
            level=p.level,
            next_level=next_level,
            hits_to_next=hits_to_next,
        ),
        rank=RankOut(position=p.rank[0], total=p.rank[1]) if p.rank else None,
        stats=StatsOut(reports=p.stats.reports, hits=p.stats.hits, gps_verified=p.stats.gps_verified),
        movements=[MovementOut(**vars(m)) for m in p.movements],
    )
