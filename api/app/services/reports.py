# Logica de check-ins, reports, vots i parades

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from app.auth import CurrentUser
from app.repositories import reports_repo
from app.schemas.reports import (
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


def _today():
    return datetime.now(LOCAL_TZ).date()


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

    stops: list[StopOut] = []
    for idx, (seq, stop_id, name, dep_s) in enumerate(raw_stops):
        expected = (
            _format_hhmm(dep_s + delay_s)
            if delay_s is not None and train_status != "cancellat"
            else None
        )
        passed = train_status == "finalitzat" or (next_index is not None and idx < next_index)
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

    return TrainStopsOut(
        trip_id=trip_id,
        route=route,
        headsign=headsign,
        live=live,
        riders=riders,
        checked_in=checked_in,
        gps_verified=gps_verified,
        stops=stops,
    )
