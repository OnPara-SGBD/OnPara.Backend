"""Bloc 4 · Usuaris, reputació i històric: lògica de negoci.

Els endpoints de routers/usuaris.py criden aquestes funcions, i aquestes criden
repositories/usuaris_repo.py per llegir i escriure a Redis i PostgreSQL.

Sessions: en entrar, l'API retorna un token JWT signat amb JWT_SECRET. L'app
l'envia a cada petició a la capçalera "Authorization: Bearer <token>".
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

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


# --- Reputació i perfil (RF-23, RF-27, RF-28) ------------------------------------

# Nivells de reputació (proposta del bloc 4, es poden ajustar). Es calculen a partir
# del número de RF-23 i de quants reports s'han comprovat, perquè no s'arribi a un
# nivell alt per casualitat amb 2 encerts.
NEW_MAX_EVALUATED = 5           # amb menys reports comprovats, encara és "nou"
LOW_MAX_REPUTATION = 0.4        # per sota, "poc fiable"
TRUSTED_MIN_REPUTATION = 0.75   # "fiable" = etiqueta "Viatger fiable" (RF-27)
TRUSTED_MIN_EVALUATED = 10
TOP_MIN_REPUTATION = 0.9        # "molt fiable"
TOP_MIN_EVALUATED = 30

Level = Literal["nou", "poc_fiable", "mitja", "fiable", "molt_fiable"]


def reputation_formula(hits: int, evaluated: int) -> float:
    """RF-23: (encerts + 1) / (reports comprovats + 2). Un usuari nou val 0,5."""
    return round((hits + 1) / (evaluated + 2), 4)


def reputation_level(reputation: float, evaluated: int) -> Level:
    if evaluated < NEW_MAX_EVALUATED:
        return "nou"
    if reputation >= TOP_MIN_REPUTATION and evaluated >= TOP_MIN_EVALUATED:
        return "molt_fiable"
    if reputation >= TRUSTED_MIN_REPUTATION and evaluated >= TRUSTED_MIN_EVALUATED:
        return "fiable"
    return "poc_fiable" if reputation < LOW_MAX_REPUTATION else "mitja"


def is_trusted(reputation: float, evaluated: int) -> bool:
    """Viatger fiable (RF-27): nivell "fiable" o "molt fiable"."""
    return reputation_level(reputation, evaluated) in ("fiable", "molt_fiable")


def next_level(level: Level, hits: int, evaluated: int) -> tuple[Level, int] | None:
    """El nivell següent ("fiable" o "molt fiable") i quants encerts seguits falten per arribar-hi."""
    if level == "molt_fiable":
        return None
    target: Level = "molt_fiable" if level == "fiable" else "fiable"
    goal = ("fiable", "molt_fiable") if target == "fiable" else ("molt_fiable",)
    for extra in range(1, 1000):
        if reputation_level(reputation_formula(hits + extra, evaluated + extra), evaluated + extra) in goal:
            return target, extra
    return None


@dataclass(frozen=True)
class Profile:
    stats: usuaris_repo.ProfileStats
    reputation: float
    level: Level
    next_level: tuple[Level, int] | None
    rank: tuple[int, int] | None  # (posició, total)
    movements: list[usuaris_repo.Movement]


async def get_profile(user_id: int) -> Profile:
    """Estadístiques i moviments (PostgreSQL), reputació i posició al rànquing (Redis)."""
    stats = await usuaris_repo.get_profile_stats(user_id)
    reputation = await usuaris_repo.get_reputation(user_id)
    if reputation is None or not 0 <= reputation <= 1:
        # rep:ranking no té l'usuari, o hi ha un valor impossible (la reputació va de 0 a 1):
        # PostgreSQL és la font de veritat, així que es recalcula des de l'historial i es corregeix Redis
        reputation = reputation_formula(stats.hits, stats.evaluated)
        await usuaris_repo.set_reputation(user_id, reputation)
    level = reputation_level(reputation, stats.evaluated)
    return Profile(
        stats=stats,
        reputation=reputation,
        level=level,
        next_level=next_level(level, stats.hits, stats.evaluated),
        rank=await usuaris_repo.get_rank(user_id),
        movements=await usuaris_repo.get_movements(user_id),
    )


# --- Estadístiques de puntualitat (RF-38) -------------------------------------------

MADRID = ZoneInfo("Europe/Madrid")
LATE_MIN = 5         # a partir de quants minuts de retard diem que un tren "arriba tard" (proposta)
STATS_WEEKS = 8      # quantes setmanes enrere es miren


@dataclass(frozen=True)
class DayDelay:
    day: date
    max_delay_min: int | None  # None: aquell dia no hi ha dades


@dataclass(frozen=True)
class WeekdaySummary:
    weekday: int               # 0 = dilluns ... 6 = diumenge
    days_with_data: int
    late_ratio: float | None   # 0..1, proporció de dies amb retard >= LATE_MIN
    avg_delay_min: float | None


@dataclass(frozen=True)
class TrainStats:
    weekday: int
    days: list[DayDelay]           # els últims STATS_WEEKS dies d'aquest dia de la setmana, del més antic al més nou
    summary: WeekdaySummary        # el resum d'aquest dia de la setmana
    by_weekday: list[WeekdaySummary]


def _summary(weekday: int, delays: list[int]) -> WeekdaySummary:
    if not delays:
        return WeekdaySummary(weekday, 0, None, None)
    late = sum(1 for d in delays if d >= LATE_MIN)
    return WeekdaySummary(weekday, len(delays), round(late / len(delays), 2), round(sum(delays) / len(delays), 1))


async def get_train_stats(trip_id: str, weekday: int | None = None, today: date | None = None) -> TrainStats:
    """Puntualitat del tren per dia de la setmana a partir de les Time Series (RF-38)."""
    today = today or datetime.now(MADRID).date()
    weekday = today.weekday() if weekday is None else weekday
    start_day = today - timedelta(days=7 * STATS_WEEKS)
    start = datetime.combine(start_day, time(0, 0), MADRID)
    end = datetime.combine(today, time(0, 0), MADRID)  # fins ahir: avui encara no ha acabat

    rows = await usuaris_repo.get_hourly_max_delays(
        trip_id, int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1
    )
    # De les hores al dia d'aquí (amb el canvi d'hora inclòs): el màxim de les hores de cada dia
    by_day: dict[date, int] = {}
    for ts, value in rows:
        day = datetime.fromtimestamp(ts / 1000, MADRID).date()
        by_day[day] = max(by_day.get(day, 0), round(value / 60))

    days = []
    for weeks_ago in range(STATS_WEEKS, 0, -1):
        day = today - timedelta(days=(today.weekday() - weekday) % 7 or 7) - timedelta(weeks=weeks_ago - 1)
        days.append(DayDelay(day, by_day.get(day)))

    by_weekday = [
        _summary(wd, [delay for day, delay in by_day.items() if day.weekday() == wd]) for wd in range(7)
    ]
    return TrainStats(weekday=weekday, days=days, summary=by_weekday[weekday], by_weekday=by_weekday)
