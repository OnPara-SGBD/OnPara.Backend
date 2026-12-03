# Logica de check-ins, reports, vots i parades

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from app.auth import CurrentUser
from app.repositories import reports_repo
from app.schemas.reports import (
    BoardingOut,
    CheckinIn,
    CheckinOut,
    ReportIn,
    ReportOut,
    StopOut,
    TrainLive,
    TrainStopsOut,
    VoteOut,
)

RATE_LIMIT_MAX = 5
LOCAL_TZ = ZoneInfo("Europe/Madrid")

# Quan es pot dir "He pujat" o reportar un tren (vegeu decide_boarding)
BOARD_BEFORE_S = 15 * 60   # des de 15 min abans de sortir (la gent puja amb el tren a l'andana)
BOARD_AFTER_S = 30 * 60    # fins a 30 min després de l'arribada prevista, comptant-hi el retard
LIVE_FRESH_S = 15 * 60     # una dada en directe de Renfe de fa menys de 15 min encara val


def _today():
    return datetime.now(LOCAL_TZ).date()


@dataclass(frozen=True)
class Boarding:
    allowed: bool
    reason: str | None = None     # per què no, en una frase per a l'usuari
    opens_at: str | None = None   # "07:50": a partir de quan, si encara és d'hora


ENDED_MARGIN_S = 10 * 60


def schedule_passed(time_s: int, delay_s: int | None, now: datetime | None = None) -> bool:
    """Si l'hora de l'horari d'avui (segons des de mitjanit) + el retard ja és a menys de 10 min d'ara."""
    now = (now or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ)
    now_s = now.hour * 3600 + now.minute * 60 + now.second
    return time_s + max(delay_s or 0, 0) - ENDED_MARGIN_S <= now_s


def _fresh(updated_at: str | None, now: datetime) -> bool:
    try:
        when = datetime.fromisoformat((updated_at or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return (now - when).total_seconds() <= LIVE_FRESH_S


def decide_boarding(now: datetime, schedule: reports_repo.TripSchedule | None, live: dict[str, str]) -> Boarding:
    """Si ara es pot dir que s'ha pujat a aquest tren (i reportar-hi). Funció pura: es prova sense bases.

    1. Si el tren no existeix (ni a l'horari ni en directe), no.
    2. Si Renfe diu que està cancel·lat, no.
    3. Si Renfe diu ara mateix que circula, sí.
    4. Si no, l'horari: avui (o ahir, per als trens de després de mitjanit), des de 15 min abans
       de sortir fins a 30 min després d'arribar, comptant-hi el retard que se sàpiga.
       "finalitzat" també passa per l'horari: Renfe deixa de publicar alguns trens abans que
       arribin, i si l'horari diu que encara circula, encara s'hi pot ser.
    """
    status = live.get("status") if live else None
    if schedule is None and not live:
        return Boarding(False, "Aquest tren no existeix a l'horari de Renfe.")
    if status == "cancellat":
        return Boarding(False, "Aquest tren està cancel·lat: avui no circula.")
    if status == "en_curs" and _fresh(live.get("updated_at"), now):
        return Boarding(True)
    if schedule is None:
        if status == "finalitzat":
            return Boarding(False, "Aquest tren ja ha arribat al final del recorregut.")
        return Boarding(False, "Ara mateix no tenim dades d'aquest tren.")

    try:
        delay = max(int(float(live.get("delay_s") or 0)), 0)
    except ValueError:
        delay = 0
    today = now.astimezone(LOCAL_TZ).date()
    windows = []
    for day, runs in ((today, schedule.runs_today), (today - timedelta(days=1), schedule.runs_yesterday)):
        if runs:
            midnight = datetime.combine(day, time(0), LOCAL_TZ)
            windows.append((
                midnight + timedelta(seconds=schedule.first_departure_s - BOARD_BEFORE_S),
                midnight + timedelta(seconds=schedule.last_arrival_s + delay + BOARD_AFTER_S),
            ))
    if any(start <= now <= end for start, end in windows):
        return Boarding(True)
    upcoming = sorted(start for start, _ in windows if start > now)
    if upcoming:
        opens = upcoming[0].astimezone(LOCAL_TZ).strftime("%H:%M")
        return Boarding(False, f"Aquest tren encara no ha sortit. Hi podràs pujar a partir de les {opens}.", opens)
    if windows:
        return Boarding(False, "Aquest tren ja ha fet el recorregut d'avui.")
    return Boarding(False, "Aquest tren no circula avui.")


async def check_boarding(trip_id: str, live: dict[str, str] | None = None) -> Boarding:
    schedule, live = await reports_repo.get_boarding_info(trip_id, _today(), live)
    return decide_boarding(datetime.now(LOCAL_TZ), schedule, live)


async def _require_boarding(trip_id: str) -> None:
    """409 si ara no es pot pujar a aquest tren (en lloc d'acceptar check-ins i reports de qualsevol)."""
    boarding = await check_boarding(trip_id)
    if not boarding.allowed:
        raise HTTPException(status.HTTP_409_CONFLICT, boarding.reason)


def _format_hhmm(total_seconds: int) -> str:
    # GTFS pot tenir hores >= 24:00 (trens nocturns)
    minutes = (total_seconds // 60) % (24 * 60)
    hours, mins = divmod(minutes, 60)
    return f"{hours:02d}:{mins:02d}"


def _incident_to_out(item: dict[str, str], my_vote: int | None = None) -> ReportOut:
    delay_raw = item.get("observed_delay_min")
    comment_raw = item.get("comment") or None
    return ReportOut(
        report_id=int(item["report_id"]),
        trip_id=item["trip_id"],
        user_id=int(item["user_id"]),
        alias=item["alias"],
        category=item["category"],
        observed_delay_min=int(delay_raw) if delay_raw not in (None, "") else None,
        comment=comment_raw,
        gps_verified=item.get("gps_verified") == "1",
        status=item.get("status", "per_confirmar"),
        confirmations=int(item.get("confirmations", "0")),
        denials=int(item.get("denials", "0")),
        created_at=item["created_at"],
        my_vote=my_vote,
    )


async def checkin(trip_id: str, user: CurrentUser, data: CheckinIn | None = None) -> CheckinOut:
    await _require_boarding(trip_id)
    near = False
    if data is not None:
        near = await reports_repo.is_near_train(trip_id, data.lat, data.lon)

    already, riders, gps_verified = await reports_repo.add_checkin(
        user.id,
        trip_id,
        _today(),
        gps_verified=near,
    )
    if not already:
        await reports_repo.publish_trip_event(
            trip_id,
            {"type": "riders", "trip_id": trip_id, "riders": riders},
        )
    return CheckinOut(
        trip_id=trip_id,
        riders=riders,
        already=already,
        gps_verified=gps_verified,
    )


async def create_report(data: ReportIn, user: CurrentUser) -> ReportOut:
    # Abans de l'antispam: un report a un tren que no circula no ha de gastar cap dels 5 permesos
    await _require_boarding(data.trip_id)
    allowed = await reports_repo.check_rate_limit(user.id, RATE_LIMIT_MAX)
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Massa reports en poc temps (màxim 5 cada 10 minuts).",
        )

    today = _today()
    gps_verified = await reports_repo.has_verified_checkin(user.id, data.trip_id, today)
    if not gps_verified and data.lat is not None and data.lon is not None:
        gps_verified = await reports_repo.is_near_train(data.trip_id, data.lat, data.lon)

    comment = data.comment if data.comment else None
    incident = await reports_repo.create_report(
        user_id=user.id,
        alias=user.username,
        trip_id=data.trip_id,
        service_date=today,
        category=data.category,
        observed_delay_min=data.observed_delay_min,
        comment=comment,
        gps_verified=gps_verified,
    )
    await reports_repo.publish_trip_event(
        data.trip_id,
        {"type": "report", "report": incident},
    )
    return _incident_to_out(incident)


async def list_reports(trip_id: str, user: CurrentUser) -> list[ReportOut]:
    incidents, my_votes = await reports_repo.list_trip_reports(trip_id, user.id)
    return [_incident_to_out(item, my_votes.get(int(item["report_id"]))) for item in incidents]


async def vote_report(report_id: int, vote: int, user: CurrentUser) -> VoteOut:
    meta = await reports_repo.get_report_meta(report_id)
    if meta is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report no trobat.")

    trip_id, owner_id, current_status = meta
    if current_status == "eliminat":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report no trobat.")
    if owner_id == user.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No pots votar el teu propi report.")

    confirmations, denials, report_status = await reports_repo.upsert_vote(report_id, user.id, vote)
    await reports_repo.publish_trip_event(
        trip_id,
        {
            "type": "vots",
            "report_id": report_id,
            "confirmations": confirmations,
            "denials": denials,
            "status": report_status,
        },
    )
    return VoteOut(
        report_id=report_id,
        confirmations=confirmations,
        denials=denials,
        status=report_status,
        my_vote=vote,
    )


async def get_train_stops(trip_id: str, user: CurrentUser) -> TrainStopsOut:
    header, raw_stops = await reports_repo.get_trip_stops(trip_id)
    if header is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tren no trobat.")

    route, headsign = header
    live_raw = await reports_repo.get_train_live(trip_id)
    riders, checked_in = await reports_repo.riders_info(trip_id, user.id)
    gps_verified = await reports_repo.has_verified_checkin(user.id, trip_id, _today())

    live: TrainLive | None = None
    delay_s: int | None = None
    next_stop_id: str | None = None
    train_status: str | None = None

    if live_raw:
        train_status = live_raw.get("status")
        delay_s = int(live_raw["delay_s"]) if "delay_s" in live_raw else None
        next_stop_id = live_raw.get("next_stop_id")
        live = TrainLive(
            status=train_status,
            delay_s=delay_s,
            next_stop_name=live_raw.get("next_stop_name"),
            updated_at=live_raw.get("updated_at"),
        )

    next_index = next((i for i, s in enumerate(raw_stops) if s[1] == next_stop_id), None)
    # "finalitzat" només si l'horari hi està d'acord: Renfe deixa de publicar alguns trens abans d'arribar
    finished = train_status == "finalitzat" and bool(raw_stops) and schedule_passed(raw_stops[-1][3], delay_s)

    stops: list[StopOut] = []
    for idx, (seq, stop_id, name, dep_s) in enumerate(raw_stops):
        expected = (
            _format_hhmm(dep_s + delay_s)
            if delay_s is not None and train_status != "cancellat"
            else None
        )
        passed = finished or (next_index is not None and idx < next_index)
        is_next = train_status == "en_curs" and next_index == idx
        stops.append(
            StopOut(
                stop_sequence=seq,
                stop_id=stop_id,
                name=name,
                scheduled=_format_hhmm(dep_s),
                expected=expected,
                passed=passed,
                is_next=is_next,
            )
        )

    # Perquè la pantalla sàpiga si ha d'ensenyar "He pujat" i "Reportar" o explicar per què no
    boarding = await check_boarding(trip_id, live_raw)

    return TrainStopsOut(
        trip_id=trip_id,
        route=route,
        headsign=headsign,
        live=live,
        riders=riders,
        checked_in=checked_in,
        gps_verified=gps_verified,
        boarding=BoardingOut(allowed=boarding.allowed, reason=boarding.reason, opens_at=boarding.opens_at),
        stops=stops,
    )
