"""Bloc 4 · Usuaris, reputació i històric: lògica de negoci.

Els endpoints de routers/usuaris.py criden aquestes funcions, i aquestes criden
repositories/usuaris_repo.py per llegir i escriure a Redis i PostgreSQL.

Sessions: en entrar, l'API retorna un token JWT signat amb JWT_SECRET. L'app
l'envia a cada petició a la capçalera "Authorization: Bearer <token>".
"""

import asyncio
import re
import unicodedata
from collections.abc import Sequence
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


def verify_password(password_hash: str | None, password: str) -> bool:
    if password_hash is None:  # compte creat amb Google: no té contrasenya
        return False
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


async def demo_login() -> tuple[UserRow, str]:
    """Botó "Prova-la amb el compte de demo": entra com l'usuari demo de les dades de prova."""
    if not settings.auth_demo_login:
        raise InvalidCredentials
    user = await usuaris_repo.get_user_by_username("demo")
    if user is None or user.blocked:
        raise InvalidCredentials
    return user, create_token(user.id)


# --- Entrar amb Google -------------------------------------------------------------
#
# L'app mostra el botó de Google (Google Identity Services). Quan l'usuari tria el seu
# compte, Google li dona a l'app un "ID token": un JWT signat per Google amb l'identificador
# de l'usuari (sub). L'API en comprova la signatura amb les claus públiques de Google, que el
# token és per a la nostra app (aud = GOOGLE_CLIENT_ID) i que no ha caducat. De Google només
# es guarda el sub; el nom que es mostra és un àlies que tria l'usuari (RNF-12).

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
_google_keys = jwt.PyJWKClient(GOOGLE_CERTS_URL, cache_keys=True)


class GoogleNotConfigured(Exception):
    """No hi ha GOOGLE_CLIENT_ID a la configuració."""


class InvalidGoogleToken(Exception):
    """El token de Google no és vàlid, ha caducat o no és per a aquesta app."""


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str | None


def verify_google_token(credential: str) -> GoogleIdentity:
    """Comprova el token de Google. És bloquejant (la primera vegada baixa les claus de Google)."""
    try:
        key = _google_keys.get_signing_key_from_jwt(credential)
        claims = jwt.decode(credential, key.key, algorithms=["RS256"],
                            audience=settings.google_client_id, issuer=GOOGLE_ISSUERS)
    except jwt.PyJWTError as exc:
        raise InvalidGoogleToken from exc
    if not claims.get("sub") or claims.get("email_verified") is False:
        raise InvalidGoogleToken
    return GoogleIdentity(sub=str(claims["sub"]), email=claims.get("email"))


def suggest_username(email: str | None) -> str:
    """Una proposta d'àlies a partir del correu ("Oriol.Gàllard@gmail.com" -> "oriol.gallard")."""
    local = (email or "").split("@")[0]
    ascii_only = unicodedata.normalize("NFKD", local).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9_.-]", "", ascii_only).lower()[:24]
    return name if len(name) >= 3 else "viatger"


@dataclass(frozen=True)
class GoogleLogin:
    user: UserRow | None       # None: és la primera vegada i ha de triar un àlies
    token: str | None
    suggestion: str | None     # proposta d'àlies si ha de triar-ne un


async def login_with_google(credential: str, username: str | None = None) -> GoogleLogin:
    """Entra amb Google. La primera vegada cal un àlies: sense, retorna una proposta.

    Llança GoogleNotConfigured, InvalidGoogleToken, BlockedUser o UsernameTaken.
    """
    if not settings.google_client_id:
        raise GoogleNotConfigured
    identity = await asyncio.to_thread(verify_google_token, credential)

    user = await usuaris_repo.get_user_by_google_sub(identity.sub)
    if user is None:
        if username is None:
            return GoogleLogin(None, None, await _free_username(suggest_username(identity.email)))
        user = await usuaris_repo.create_google_user(username, identity.sub)
        await usuaris_repo.init_reputation(user.id)
    if user.blocked:
        raise BlockedUser
    return GoogleLogin(user, create_token(user.id), None)


async def _free_username(base: str) -> str:
    """base, o base amb un número al darrere si ja hi ha algú que es diu així."""
    if await usuaris_repo.get_user_by_username(base) is None:
        return base
    for n in range(2, 100):
        candidate = f"{base[:27]}{n}"
        if await usuaris_repo.get_user_by_username(candidate) is None:
            return candidate
    return base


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


def _daily_max(rows: list[tuple[int, float]]) -> dict[date, int]:
    """De les hores (segons) al dia d'aquí, amb el canvi d'hora inclòs: el màxim de cada dia, en minuts."""
    by_day: dict[date, int] = {}
    for ts, value in rows:
        day = datetime.fromtimestamp(ts / 1000, MADRID).date()
        by_day[day] = max(by_day.get(day, 0), round(value / 60))
    return by_day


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
    by_day = _daily_max(rows)

    days = []
    for weeks_ago in range(STATS_WEEKS, 0, -1):
        day = today - timedelta(days=(today.weekday() - weekday) % 7 or 7) - timedelta(weeks=weeks_ago - 1)
        days.append(DayDelay(day, by_day.get(day)))

    by_weekday = [
        _summary(wd, [delay for day, delay in by_day.items() if day.weekday() == wd]) for wd in range(7)
    ]
    return TrainStats(weekday=weekday, days=days, summary=by_weekday[weekday], by_weekday=by_weekday)


# --- Rànquing de viatgers (RF-29) ---------------------------------------------------

@dataclass(frozen=True)
class RankedUser:
    position: int
    user_id: int
    username: str
    reputation: float
    level: Level
    evaluated: int


@dataclass(frozen=True)
class UserRanking:
    total: int
    top: list[RankedUser]
    me: RankedUser | None   # la meva posició, si he iniciat sessió


async def get_user_ranking(limit: int = 10, me_id: int | None = None) -> UserRanking:
    """Els viatgers amb més reputació (rep:ranking a Redis) amb el nom i el nivell (PostgreSQL)."""
    top, total = await usuaris_repo.get_top_reputations(limit)
    my_rank = await usuaris_repo.get_rank(me_id) if me_id is not None else None
    my_score = await usuaris_repo.get_reputation(me_id) if my_rank else None

    ids = [user_id for user_id, _ in top] + ([me_id] if my_rank else [])
    summaries = await usuaris_repo.get_user_summaries(ids)

    def entry(position: int, user_id: int, reputation: float) -> RankedUser | None:
        summary = summaries.get(user_id)
        if summary is None:  # a Redis hi ha un usuari que ja no existeix
            return None
        return RankedUser(position, user_id, summary.username, reputation,
                          reputation_level(reputation, summary.evaluated), summary.evaluated)

    ranked = [entry(i + 1, user_id, score) for i, (user_id, score) in enumerate(top)]
    me = entry(my_rank[0], me_id, my_score) if my_rank and my_score is not None else None
    return UserRanking(total=total, top=[r for r in ranked if r], me=me)


# --- Rànquing de trens més impuntuals (RF-40) ----------------------------------------

RANKING_MIN_DAYS = 3   # un tren amb menys dies d'històric no entra al rànquing


@dataclass(frozen=True)
class LateTrain:
    trip_id: str
    info: usuaris_repo.TripInfo | None
    days_with_data: int
    late_ratio: float      # 0..1
    avg_delay_min: float
    max_delay_min: int


async def get_train_ranking(days: int = 30, limit: int = 10, route: str | None = None,
                            today: date | None = None) -> list[LateTrain]:
    """Els trens que arriben tard més sovint els últims `days` dies (totes les Time Series amb TS.MRANGE)."""
    today = today or datetime.now(MADRID).date()
    start = datetime.combine(today - timedelta(days=days), time(0, 0), MADRID)
    end = datetime.combine(today, time(0, 0), MADRID)
    series = await usuaris_repo.get_all_hourly_max_delays(
        int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1, route
    )

    trains = []
    for trip_id, rows in series.items():
        delays = list(_daily_max(rows).values())
        if len(delays) < RANKING_MIN_DAYS:
            continue
        summary = _summary(0, delays)
        trains.append(LateTrain(trip_id, None, summary.days_with_data, summary.late_ratio,
                                summary.avg_delay_min, max(delays)))
    trains.sort(key=lambda t: (-t.late_ratio, -t.avg_delay_min, t.trip_id))
    trains = trains[:limit]

    info = await usuaris_repo.get_trips_info([t.trip_id for t in trains])
    return [LateTrain(t.trip_id, info.get(t.trip_id), t.days_with_data, t.late_ratio,
                      t.avg_delay_min, t.max_delay_min) for t in trains]


# --- Previsió de retard (RF-39) -------------------------------------------------------

FORECAST_REPORTS_WINDOW_MIN = 30   # reports que es tenen en compte: els dels últims 30 minuts
OFFICIAL_WEIGHT = 3.0              # el que diu Renfe ara mateix és la font més fiable
REPORTS_MAX_WEIGHT = 2.0           # els reports sumen la reputació dels autors, fins a 2
HISTORY_WEIGHT = 1.0               # l'històric del mateix dia de la setmana
GPS_FACTOR = 2.0                   # un report des del tren (check-in) pesa el doble (RF-26)
LIVE_LATE_PROBABILITY = 0.9        # si les dades en directe diuen "tard", 90 % (encara pot recuperar)

Confidence = Literal["alta", "mitjana", "baixa"]


@dataclass(frozen=True)
class Forecast:
    expected_delay_min: int | None     # None: no hi ha cap dada per fer-la
    late_probability: float | None     # 0..1, probabilitat d'arribar 5 min tard o més
    confidence: Confidence | None
    cancelled: bool
    official_min: int | None           # el que diu Renfe ara
    reports_min: float | None          # mitjana ponderada dels reports recents
    reports_count: int
    history_avg_min: float | None      # retard mitjà aquest dia de la setmana
    history_late_ratio: float | None
    history_days: int


def _weighted(values: Sequence[tuple[float, float]]) -> float | None:
    total = sum(w for _, w in values)
    return sum(x * w for x, w in values) / total if total > 0 else None


def forecast_delay(official_min: int | None, reports: Sequence[tuple[float, float]],
                   history: WeekdaySummary, cancelled: bool = False) -> Forecast:
    """Combina les tres fonts amb pesos. Funció pura, per poder-la provar sense bases de dades.

    - reports: [(minuts de retard que diu el report, pes = reputació de l'autor × 2 si té GPS)]
    - Retard previst: mitjana ponderada de Renfe (pes 3), els reports (pes = reputació sumada,
      fins a 2) i l'històric d'aquest dia de la setmana (pes 1, si hi ha 3 dies o més).
    - Probabilitat d'arribar tard: les dades en directe compten com un 90 % si indiquen 5 min
      o més de retard (i un 10 % si no), i l'històric amb el seu percentatge de dies tard.
    """
    reports_min = _weighted(reports)
    reports_weight = min(sum(w for _, w in reports), REPORTS_MAX_WEIGHT)
    history_ok = history.days_with_data >= RANKING_MIN_DAYS and history.avg_delay_min is not None

    common = dict(official_min=official_min, reports_min=None if reports_min is None else round(reports_min, 1),
                  reports_count=len(reports), history_avg_min=history.avg_delay_min,
                  history_late_ratio=history.late_ratio, history_days=history.days_with_data)
    if cancelled:
        return Forecast(None, None, "alta", True, **common)

    live: list[tuple[float, float]] = []
    if official_min is not None:
        live.append((max(official_min, 0), OFFICIAL_WEIGHT))
    if reports_min is not None and reports_weight > 0:
        live.append((reports_min, reports_weight))
    sources = live + ([(history.avg_delay_min, HISTORY_WEIGHT)] if history_ok else [])
    expected = _weighted(sources)
    if expected is None:
        return Forecast(None, None, None, False, **common)

    live_expected = _weighted(live)
    probability = _weighted(
        ([(LIVE_LATE_PROBABILITY if live_expected >= LATE_MIN else 1 - LIVE_LATE_PROBABILITY,
            sum(w for _, w in live))] if live_expected is not None else [])
        + ([(history.late_ratio, HISTORY_WEIGHT)] if history_ok else [])
    )
    if official_min is not None:
        confidence: Confidence = "alta"
    elif live or history.days_with_data >= 6:
        confidence = "mitjana"
    else:
        confidence = "baixa"
    return Forecast(round(expected), round(probability, 2), confidence, False, **common)


async def get_forecast(trip_id: str, now: datetime | None = None) -> Forecast:
    """Previsió del retard d'un tren per avui amb Renfe, els reports i l'històric (RF-39)."""
    now = now or datetime.now(MADRID)
    train = await usuaris_repo.get_live_train(trip_id)
    since_ms = int((now - timedelta(minutes=FORECAST_REPORTS_WINDOW_MIN)).timestamp() * 1000)
    recent = await usuaris_repo.get_recent_reports(trip_id, since_ms)
    stats = await get_train_stats(trip_id, today=now.astimezone(MADRID).date())

    reports: list[tuple[float, float]] = []
    for report in recent:
        if report.category == "retard" and report.observed_delay_min is not None:
            minutes = report.observed_delay_min
        elif report.category == "puntual":
            minutes = 0
        else:
            continue  # "ple", "sense clima"... no diuen res del retard
        reports.append((minutes, report.reputation * (GPS_FACTOR if report.gps_verified else 1)))

    official = None
    if train.status == "en_curs" and train.delay_s is not None:
        official = round(train.delay_s / 60)
    return forecast_delay(official, reports, stats.summary, cancelled=train.status == "cancellat")


# --- Moderació (RF-41) ------------------------------------------------------------------

class CannotBlock(Exception):
    """Un administrador no es pot bloquejar a si mateix ni a un altre administrador."""


async def set_blocked(admin_id: int, user_id: int, blocked: bool) -> usuaris_repo.UserSummary | None:
    """Bloqueja o desbloqueja un usuari. Bloquejat: no pot entrar, els seus tokens deixen de
    funcionar i surt del rànquing. En desbloquejar-lo, hi torna amb la reputació recalculada."""
    target = await usuaris_repo.get_user_by_id(user_id)
    if target is None:
        return None
    if target.id == admin_id or target.role == "admin":
        raise CannotBlock
    await usuaris_repo.set_blocked(user_id, blocked)
    summary = (await usuaris_repo.get_user_summaries([user_id]))[user_id]
    if blocked:
        await usuaris_repo.remove_from_ranking(user_id)
    else:
        await usuaris_repo.set_reputation(user_id, reputation_formula(summary.hits, summary.evaluated))
    return summary
