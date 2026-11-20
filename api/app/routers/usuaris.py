"""Bloc 4 · Usuaris, reputació i històric: endpoints de l'API.

- Sessió i perfil: POST /auth/register, POST /auth/login, POST /auth/google, POST /auth/demo,
  GET /auth/providers, GET /auth/me, GET /profile
- Històric: GET /trains/{trip_id}/stats i GET /trains/{trip_id}/forecast
- Rànquings: GET /ranking/users i GET /ranking/trains
- Moderació (només admin): GET /admin/reports, DELETE /admin/reports/{id},
  GET /admin/users, POST i DELETE /admin/users/{id}/block
Cada endpoint crida el servei del bloc (app/services/usuaris.py).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import CurrentUser, admin_user, logged_in_user, optional_user
from app.config import settings
from app.repositories import usuaris_repo
from app.repositories.usuaris_repo import UsernameTaken, UserRow
from app.schemas.usuaris import (
    DayDelayOut,
    AuthProvidersOut,
    ForecastOut,
    GoogleLoginIn,
    GoogleLoginOut,
    LateTrainOut,
    LoginIn,
    ModerationReportOut,
    ModerationUserOut,
    MovementOut,
    ProfileOut,
    RankedUserOut,
    RankOut,
    RegisterIn,
    ReputationOut,
    SessionOut,
    StatsOut,
    TrainRankingOut,
    TrainStatsOut,
    UserOut,
    UserRankingOut,
    WeekdaySummaryOut,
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


@router.get("/auth/providers", summary="Maneres d'entrar que ofereix el servidor")
async def auth_providers() -> AuthProvidersOut:
    return AuthProvidersOut(
        google_client_id=settings.google_client_id or None,
        demo=settings.auth_demo_login,
    )


@router.post(
    "/auth/google",
    summary="Entrar amb Google",
    responses={
        401: {"description": "El token de Google no és vàlid"},
        403: {"description": "Compte bloquejat"},
        409: {"description": "L'àlies triat ja existeix"},
        503: {"description": "Google no està configurat al servidor"},
    },
)
async def google_login(body: GoogleLoginIn) -> GoogleLoginOut:
    """La primera vegada, sense `username`, retorna `needs_username` i una proposta d'àlies.
    L'app la mostra, l'usuari la confirma o la canvia i es torna a cridar amb el mateix `credential`."""
    try:
        result = await service.login_with_google(body.credential, body.username)
    except service.GoogleNotConfigured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Entrar amb Google no està configurat.") from None
    except service.InvalidGoogleToken:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Google no ha confirmat el compte. Torna-ho a provar.") from None
    except service.BlockedUser:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Aquest compte està bloquejat.") from None
    except UsernameTaken:
        raise HTTPException(status.HTTP_409_CONFLICT, "Aquest nom d'usuari ja existeix.") from None
    if result.user is None:
        return GoogleLoginOut(session=None, needs_username=True, suggestion=result.suggestion)
    return GoogleLoginOut(session=_session(result.user, result.token), needs_username=False, suggestion=None)


@router.post("/auth/demo", summary="Entrar amb el compte de demo", responses={404: {"description": "Desactivat"}})
async def demo_login() -> SessionOut:
    try:
        user, token = await service.demo_login()
    except service.InvalidCredentials:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "El compte de demo no està disponible.") from None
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


@router.get("/trains/{trip_id}/stats", summary="Puntualitat del tren per dia de la setmana (RF-38)")
async def train_stats(
    trip_id: str,
    weekday: Annotated[int | None, Query(ge=0, le=6, description="0 = dilluns; per defecte, el d'avui")] = None,
) -> TrainStatsOut:
    stats = await service.get_train_stats(trip_id, weekday)
    return TrainStatsOut(
        trip_id=trip_id,
        weekday=stats.weekday,
        late_threshold_min=service.LATE_MIN,
        days=[DayDelayOut(day=d.day, max_delay_min=d.max_delay_min) for d in stats.days],
        summary=WeekdaySummaryOut(**vars(stats.summary)),
        by_weekday=[WeekdaySummaryOut(**vars(s)) for s in stats.by_weekday],
    )


@router.get("/trains/{trip_id}/forecast", summary="Previsió del retard d'avui: Renfe, reports i històric (RF-39)")
async def train_forecast(trip_id: str) -> ForecastOut:
    f = await service.get_forecast(trip_id)
    return ForecastOut(trip_id=trip_id, late_threshold_min=service.LATE_MIN, **vars(f))


# --- Rànquings (RF-29, RF-40) ---

@router.get("/ranking/users", summary="Viatgers amb més reputació (RF-29)")
async def user_ranking(
    me: Annotated[CurrentUser | None, Depends(optional_user)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> UserRankingOut:
    ranking = await service.get_user_ranking(limit, me.id if me else None)
    return UserRankingOut(
        total=ranking.total,
        top=[RankedUserOut(**vars(u)) for u in ranking.top],
        me=RankedUserOut(**vars(ranking.me)) if ranking.me else None,
    )


@router.get("/ranking/trains", summary="Trens que arriben tard més sovint (RF-40)")
async def train_ranking(
    days: Annotated[int, Query(ge=7, le=90, description="Dies enrere")] = 30,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    route: Annotated[str | None, Query(max_length=20, description="Només una línia, per exemple R11")] = None,
) -> TrainRankingOut:
    trains = await service.get_train_ranking(days, limit, route)
    return TrainRankingOut(
        days=days,
        late_threshold_min=service.LATE_MIN,
        trains=[
            LateTrainOut(
                trip_id=t.trip_id,
                route=t.info.route if t.info else None,
                departure=t.info.departure if t.info else None,
                origin=t.info.origin if t.info else None,
                destination=t.info.destination if t.info else None,
                days_with_data=t.days_with_data,
                late_ratio=t.late_ratio,
                avg_delay_min=t.avg_delay_min,
                max_delay_min=t.max_delay_min,
            )
            for t in trains
        ],
    )


# --- Moderació (RF-41), només administradors ---

Admin = Annotated[CurrentUser, Depends(admin_user)]


def _moderation_user(u: usuaris_repo.UserSummary) -> ModerationUserOut:
    return ModerationUserOut(**vars(u), reputation=service.reputation_formula(u.hits, u.evaluated))


@router.get("/admin/reports", summary="Reports més nous, per moderar-los (RF-41)")
async def moderation_reports(
    _admin: Admin,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    include_removed: bool = False,
) -> list[ModerationReportOut]:
    return [ModerationReportOut(**vars(r)) for r in await usuaris_repo.list_reports(limit, include_removed)]


@router.delete("/admin/reports/{report_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Eliminar un report (RF-41)")
async def remove_report(report_id: int, _admin: Admin) -> None:
    if await usuaris_repo.remove_report(report_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report no trobat.")


@router.get("/admin/users", summary="Buscar usuaris (RF-41)")
async def moderation_users(
    _admin: Admin,
    q: Annotated[str, Query(max_length=30, description="Part del nom d'usuari")] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> list[ModerationUserOut]:
    return [_moderation_user(u) for u in await usuaris_repo.search_users(q, limit)]


async def _set_blocked(admin: CurrentUser, user_id: int, blocked: bool) -> ModerationUserOut:
    try:
        summary = await service.set_blocked(admin.id, user_id, blocked)
    except service.CannotBlock:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No es pot bloquejar un administrador.") from None
    if summary is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuari no trobat.")
    return _moderation_user(summary)


@router.post("/admin/users/{user_id}/block", summary="Bloquejar un usuari (RF-41)")
async def block_user(user_id: int, admin: Admin) -> ModerationUserOut:
    return await _set_blocked(admin, user_id, True)


@router.delete("/admin/users/{user_id}/block", summary="Desbloquejar un usuari (RF-41)")
async def unblock_user(user_id: int, admin: Admin) -> ModerationUserOut:
    return await _set_blocked(admin, user_id, False)

