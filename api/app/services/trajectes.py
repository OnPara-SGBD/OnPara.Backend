"""Bloc 2 · Horaris, trajectes i cartera: lògica de negoci.

Els endpoints de routers/trajectes.py criden aquestes funcions, i aquestes criden
repositories/trajectes_repo.py per llegir i escriure a Redis i PostgreSQL.

Repartiment de les dades del bloc:
- Cerca d'estacions: Redis Search (idx:stations), perquè ha de respondre a cada tecla.
- Trens d'un trajecte i cartera: PostgreSQL, perquè són consultes relacionals sobre
  l'horari (JOIN de stop_times amb ell mateix i el calendari) i dades que han de durar.
- Retard en directe de cada tren: Redis (train:{trip_id}, l'escriu el bloc 1).
"""

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import TripRow
from app.schemas.trajectes import (
    AvisOut,
    HabitualIn,
    HabitualOut,
    HabitualPatch,
    HorariBenchOut,
    LiveOut,
    StationNearOut,
    StationPopularOut,
    RecentSearchOut,
    StationOut,
    StationRef,
    TransferOut,
    TicketIn,
    TicketOut,
    TripOptionOut,
)

MADRID = ZoneInfo("Europe/Madrid")
DAY_S = 24 * 3600
STATION_RESULTS = 8
TRIP_RESULTS = 20
# Un tren que havia de sortir fa poc pot no haver sortit encara si porta retard
# ("08:05 · ara mateix +7 min" del disseny): es busca des d'una mica abans d'ara.
LOOKBACK_S = 30 * 60


def now_local() -> datetime:
    return datetime.now(MADRID)


# --- Cerca d'estacions (RF-04) ----------------------------------------------------------

def normalize(text: str) -> str:
    """El mateix que ingest/load_gtfs.py: "Maçanet-Massanes" -> "macanet massanes"."""
    text = unicodedata.normalize("NFKD", text.replace("l·l", "ll").replace("L·L", "LL"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def station_query(text: str) -> str | None:
    """Converteix el que escriu l'usuari en una consulta de Redis Search tolerant a errors.

    Per a cada paraula: prefix (mentre escriu: "giro" -> "girona") i, si és prou llarga,
    distància de Levenshtein 1 o 2 ("gerona" -> "girona"). Totes les paraules han de casar.
    "Barna Sants" -> "(barna*|%barna%) (sants*|%sants%)"; "barna" és un àlies de Barcelona.
    Les paraules normalitzades només tenen lletres i números, així que no cal escapar res.
    """
    parts = []
    for word in normalize(text).split():
        if len(word) < 2:
            continue  # Redis Search no fa prefixos d'una lletra
        options = [f"{word}*"]
        if len(word) >= 4:
            options.append(f"%{word}%")
        if len(word) >= 7:
            options.append(f"%%{word}%%")
        parts.append("(" + "|".join(options) + ")")
    return " ".join(parts) or None


async def search_stations(text: str) -> list[StationOut]:
    query = station_query(text)
    if query is None:
        return []
    docs = await trajectes_repo.search_stations(query, STATION_RESULTS)
    return [
        StationOut(stop_id=d["stop_id"], name=d["name"], lines=[x for x in d["lines"].split(",") if x])
        for d in docs
    ]


NEAR_KM = 15        # fins a quina distància es busquen estacions a prop
NEAR_RESULTS = 5
POPULAR_RESULTS = 6


def _lines(value: str) -> list[str]:
    return [x for x in value.split(",") if x]


def _prefer_real(stations: list[dict[str, str]]) -> list[dict[str, str]]:
    """Si una estació de prova (demo-) té el mateix nom que una de real, es mostra només la real."""
    real = {s["name"] for s in stations if not s["stop_id"].startswith("demo-")}
    return [s for s in stations if not (s["stop_id"].startswith("demo-") and s["name"] in real)]


async def near_stations(lat: float, lon: float) -> list[StationNearOut]:
    rows = await trajectes_repo.near_stations(lat, lon, NEAR_KM, NEAR_RESULTS * 2)
    return [
        StationNearOut(stop_id=r["stop_id"], name=r["name"], lines=_lines(r["lines"]), distance_m=round(float(r["dist"])))
        for r in _prefer_real(rows)[:NEAR_RESULTS]
    ]


async def popular_stations() -> list[StationPopularOut]:
    rows = await trajectes_repo.popular_stations(POPULAR_RESULTS)
    return [
        StationPopularOut(stop_id=r["stop_id"], name=r["name"], lines=_lines(r["lines"]), searches=int(r["searches"]))
        for r in rows
    ]


# --- Trens d'un trajecte (RF-05) -----------------------------------------------------

def hhmm(seconds: int) -> str:
    """Segons des de la mitjanit del dia de servei a "HH:MM" (25:10 -> 01:10)."""
    minutes = (seconds // 60) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def at(service_date: date, seconds: int) -> datetime:
    """Data i hora reals d'un temps GTFS (que pot passar de 24:00)."""
    return datetime.combine(service_date, time(0), MADRID) + timedelta(seconds=seconds)


def live_from(state: dict[str, str] | None) -> LiveOut | None:
    if not state:
        return None
    delay = state.get("delay_s")
    return LiveOut(
        status=state.get("status") or None,
        delay_s=int(float(delay)) if delay not in (None, "") else None,
        next_stop_id=state.get("next_stop_id") or None,
        next_stop_name=state.get("next_stop_name") or None,
        updated_at=state.get("updated_at") or None,
    )


def trip_option(row: TripRow, state: dict[str, str] | None) -> TripOptionOut:
    return TripOptionOut(
        trip_id=row.trip_id,
        service_date=row.service_date,
        route=row.route,
        route_color=row.route_color,
        headsign=row.headsign,
        departure=hhmm(row.departure_s),
        arrival=hhmm(row.arrival_s),
        departure_at=at(row.service_date, row.departure_s),
        arrival_at=at(row.service_date, row.arrival_s),
        duration_min=(row.arrival_s - row.departure_s) // 60,
        live=live_from(state),
    )


def still_to_leave(option: TripOptionOut, now: datetime) -> bool:
    """Si el tren encara no ha sortit de l'origen, comptant-hi el retard en directe."""
    delay = option.live.delay_s if option.live and option.live.delay_s else 0
    return option.departure_at + timedelta(seconds=max(delay, 0)) >= now - timedelta(minutes=1)


async def find_trips(
    origin: str, destination: str, day: date | None = None, after: time | None = None, limit: int = TRIP_RESULTS
) -> list[TripOptionOut]:
    """Trens que fan origen -> destinació.

    Sense dia ni hora: d'avui, a partir d'ara (i els que han de sortir fa poc però van tard).
    Amb dia i/o hora, com al web de Renfe: els d'aquell dia a partir d'aquella hora (o de les 00:00).
    """
    now = now_local()
    today = now.date()
    day = day or today
    from_now = day == today and after is None
    if from_now:
        start = max(now.hour * 3600 + now.minute * 60 + now.second - LOOKBACK_S, 0)
    else:
        start = after.hour * 3600 + after.minute * 60 if after else 0

    # Es demanen sempre prou trens: si se'n demanés només 1 i ja hagués marxat, el filtre
    # still_to_leave d'aquí sota el trauria i no en quedaria cap ("no hi ha trens" sense ser cert)
    wanted = max(limit, TRIP_RESULTS)
    # Els trens de matinada del servei del dia abans tenen hores de més de 24:00 ("24:40")
    rows = await trajectes_repo.find_trips(origin, destination, day - timedelta(days=1), start + DAY_S, wanted)
    rows += await trajectes_repo.find_trips(origin, destination, day, start, wanted)

    states = await trajectes_repo.live_states([r.trip_id for r in rows])
    options = [trip_option(r, states.get(r.trip_id)) for r in rows]
    if from_now:
        options = [o for o in options if still_to_leave(o, now)]
    options.sort(key=lambda o: o.departure_at)
    return options[:limit]


# --- Trajectes amb un transbord (RF-05) -----------------------------------------------------

MIN_CHANGE_S = 3 * 60      # temps mínim per canviar d'andana
MAX_WAIT_S = 60 * 60       # no es proposa esperar més d'una hora el segon tren
AT_RISK_CHANGE_S = 2 * 60  # amb menys d'això per canviar (comptant els retards), es marca "en risc"
TRANSFER_RESULTS = 5


def _delay(state: dict[str, str] | None) -> int:
    live = live_from(state)
    return max(live.delay_s or 0, 0) if live else 0


async def find_transfers(
    origin: str, destination: str, day: date | None = None, after: time | None = None
) -> list[TransferOut]:
    """Trajectes amb un canvi de tren, quan entre les dues estacions no n'hi ha cap de directe.

    Per a cada tren que surt de l'origen, la combinació que arriba abans a la destinació.
    Amb el retard en directe dels dos trens, es diu si el transbord està en risc.
    """
    now = now_local()
    today = now.date()
    day = day or today
    from_now = day == today and after is None
    if from_now:
        start = max(now.hour * 3600 + now.minute * 60 - LOOKBACK_S, 0)
    else:
        start = after.hour * 3600 + after.minute * 60 if after else 0

    rows = await trajectes_repo.find_transfers(
        origin, destination, day, start, MIN_CHANGE_S, MAX_WAIT_S, TRANSFER_RESULTS * 3
    )
    states = await trajectes_repo.live_states(sorted({r.leg1.trip_id for r in rows} | {r.leg2.trip_id for r in rows}))

    options: list[TransferOut] = []
    seen_second: set[str] = set()
    for row in rows:
        first = trip_option(row.leg1, states.get(row.leg1.trip_id))
        second = trip_option(row.leg2, states.get(row.leg2.trip_id))
        if from_now and not still_to_leave(first, now):
            continue
        if row.leg2.trip_id in seen_second:
            continue  # dos primers trens que porten al mateix segon: el que surt més tard (esperes menys)
        seen_second.add(row.leg2.trip_id)
        # Hi arribes a temps? arribada del primer + el seu retard vs. sortida del segon + el seu retard
        margin = (row.leg2.departure_s + _delay(states.get(row.leg2.trip_id))) - (
            row.leg1.arrival_s + _delay(states.get(row.leg1.trip_id))
        )
        options.append(
            TransferOut(
                legs=[first, second],
                transfer=StationRef(stop_id=row.station_id, name=row.station_name),
                wait_min=(row.leg2.departure_s - row.leg1.arrival_s) // 60,
                departure=first.departure,
                arrival=second.arrival,
                duration_min=(row.leg2.arrival_s - row.leg1.departure_s) // 60,
                at_risk=margin < AT_RISK_CHANGE_S,
            )
        )
    options.sort(key=lambda o: o.legs[0].departure_at)
    return options[:TRANSFER_RESULTS]


NEXT_TRIP_DAYS = 14  # fins a quants dies endavant es busca el proper tren
BENCH_RUNS = 5


async def bench(origin: str, destination: str, day: date | None = None) -> HorariBenchOut:
    """Compara la velocitat de llegir l'horari d'un dia de PostgreSQL i de la memòria cau de Redis."""
    postgres_ms, redis_ms, trains = await trajectes_repo.bench_day_trips(
        origin, destination, day or now_local().date(), BENCH_RUNS
    )
    return HorariBenchOut(
        postgres_ms=round(postgres_ms, 2), redis_ms=round(redis_ms, 3), trains=trains, runs=BENCH_RUNS
    )


async def next_trip(origin: str, destination: str, day: date | None = None, after: time | None = None) -> TripOptionOut | None:
    """El primer tren que fa el trajecte a partir del dia i l'hora demanats, mirant fins a 14 dies endavant.

    Serveix per dir "no hi ha trens; el proper és dissabte a les 07:35" quan la cerca surt buida.
    None vol dir que no n'hi ha cap: no hi ha cap tren directe entre aquestes dues estacions.
    """
    first = day or now_local().date()
    for offset in range(NEXT_TRIP_DAYS):
        # El primer dia, des de l'hora demanada (o ara); els següents, des de les 00:00
        trips = await find_trips(origin, destination, first + timedelta(days=offset), after if offset == 0 else None, 1)
        if trips:
            return trips[0]
    return None


# --- Trajectes consultats sense guardar (RF-10) ----------------------------------------

async def remember_search(user_id: int, origin: str, destination: str) -> None:
    await trajectes_repo.add_recent_search(user_id, origin, destination)
    await trajectes_repo.count_search(user_id, origin, destination)


async def recent_searches(user_id: int) -> list[RecentSearchOut]:
    pairs = await trajectes_repo.get_recent_searches(user_id)
    names = await trajectes_repo.get_station_names(sorted({s for pair in pairs for s in pair}))
    result = []
    for origin, destination in pairs:
        if origin not in names or destination not in names:
            continue  # una estació que ja no existeix
        upcoming = await find_trips(origin, destination, limit=1)
        result.append(
            RecentSearchOut(
                origin=StationRef(stop_id=origin, name=names[origin]),
                destination=StationRef(stop_id=destination, name=names[destination]),
                next_trip=upcoming[0] if upcoming else None,
            )
        )
    return result


# --- Cartera (RF-06, RF-09, RF-10) ---------------------------------------------------

PAST_DAYS = 14  # quants dies enrere es mostren els trajectes anteriors
REPORTS_WINDOW = timedelta(hours=3)  # els avisos dels viatgers que compten a la cartera


class TripNotFound(Exception):
    """El tren no passa per l'origen i després per la destinació."""


class TicketNotFound(Exception):
    """El trajecte no existeix o és d'un altre usuari."""


def ticket_out(row: trajectes_repo.TicketRow, state: dict[str, str] | None, when: str) -> TicketOut:
    live = live_from(state)
    final_delay = row.final_delay_s
    if when == "anterior" and final_delay is None and live and live.delay_s is not None:
        final_delay = live.delay_s  # l'estat en directe encara no ha caducat
    return TicketOut(
        id=row.id,
        trip_id=row.trip_id,
        service_date=row.service_date,
        origin=StationRef(stop_id=row.origin_id, name=row.origin_name),
        destination=StationRef(stop_id=row.destination_id, name=row.destination_name),
        route=row.route,
        route_color=row.route_color,
        headsign=row.headsign,
        departure=hhmm(row.departure_s) if row.departure_s is not None else None,
        arrival=hhmm(row.arrival_s) if row.arrival_s is not None else None,
        departure_at=at(row.service_date, row.departure_s) if row.departure_s is not None else None,
        arrival_at=at(row.service_date, row.arrival_s) if row.arrival_s is not None else None,
        source=row.source,
        when=when,
        live=live if when != "anterior" else None,
        final_delay_s=final_delay if when == "anterior" else None,
        habitual=row.habitual_id is not None,
    )


FINISHED_MARGIN = timedelta(minutes=10)


def has_arrived(row: trajectes_repo.TicketRow, state: dict[str, str] | None, now: datetime) -> bool:
    """Si el tren ja ha arribat a la destinació, comptant-hi el retard en directe."""
    if row.service_date < now.date() - timedelta(days=1):
        return True
    finished = bool(state and state.get("status") == "finalitzat")
    if row.arrival_s is None:  # el tren ja no és a l'horari: s'acaba el dia
        return finished or row.service_date < now.date()
    delay = live_from(state).delay_s if state else None
    arrival = at(row.service_date, row.arrival_s) + timedelta(seconds=max(delay or 0, 0))
    # Renfe deixa de publicar alguns trens fins a mitja hora abans d'arribar i aleshores consten
    # com a "finalitzat": només es creu si l'hora d'arribada (amb el retard) és a menys de 10 min
    return arrival - (FINISHED_MARGIN if finished else timedelta(0)) < now


def runs_today(row: trajectes_repo.TicketRow, now: datetime) -> bool:
    """Si el tren circula avui i, per tant, train:{trip_id} parla d'aquest viatge i no d'un altre dia.

    Inclou els trens de matinada del servei d'ahir (sortida de més de 24:00).
    """
    today = now.date()
    return row.service_date == today or (
        row.service_date == today - timedelta(days=1) and (row.departure_s or 0) >= DAY_S
    )


async def list_tickets(user_id: int) -> list[TicketOut]:
    """Primer els que encara s'han de fer (el primer d'avui marcat "avui"), després els anteriors."""
    await materialize_habituals(user_id)
    now = now_local()
    rows = await trajectes_repo.list_tickets(user_id, now.date() - timedelta(days=PAST_DAYS))
    states = await trajectes_repo.live_states(sorted({r.trip_id for r in rows if runs_today(r, now)}))

    upcoming, past = [], []
    for row in rows:
        state = states.get(row.trip_id) if runs_today(row, now) else None
        (past if has_arrived(row, state, now) else upcoming).append((row, state))

    far_future = datetime.max.replace(tzinfo=MADRID)
    upcoming.sort(key=lambda item: at(item[0].service_date, item[0].departure_s) if item[0].departure_s is not None else far_future)
    past.sort(key=lambda item: (item[0].service_date, item[0].departure_s or 0), reverse=True)

    # Avisos dels viatgers (bloc 3) dels trens d'avui que encara s'han de fer, per al senyal de la cartera
    since_ms = int((now - REPORTS_WINDOW).timestamp() * 1000)
    reports = await trajectes_repo.recent_report_counts(
        sorted({row.trip_id for row, _ in upcoming if runs_today(row, now)}), since_ms
    )

    result = []
    for i, (row, state) in enumerate(upcoming):
        when = "avui" if i == 0 and row.service_date <= now.date() else "proper"
        ticket = ticket_out(row, state, when)
        if runs_today(row, now):
            ticket.reports = reports.get(row.trip_id, 0)
        if when == "avui" and ticket.live and ticket.live.next_stop_id:
            seconds = await trajectes_repo.stop_time(row.trip_id, ticket.live.next_stop_id)
            if seconds is not None:
                ticket.next_stop_scheduled = hhmm(seconds)
        result.append(ticket)
    result += [ticket_out(row, state, "anterior") for row, state in past]
    return result


async def add_ticket(user_id: int, data: TicketIn) -> TicketOut:
    """Guarda un tren a la cartera (RF-06). Llança TripNotFound o trajectes_repo.TicketExists."""
    if data.origin_stop_id == data.destination_stop_id or not await trajectes_repo.trip_goes(
        data.trip_id, data.origin_stop_id, data.destination_stop_id
    ):
        raise TripNotFound(data.trip_id)
    service_date = data.service_date or now_local().date()
    ticket_id = await trajectes_repo.create_ticket(
        user_id, data.trip_id, service_date, data.origin_stop_id, data.destination_stop_id, data.source
    )
    ticket = await get_ticket(user_id, ticket_id)
    await schedule_reminder(ticket.id, ticket.departure_at, REMIND_DEFAULT_MIN)
    return ticket


async def get_ticket(user_id: int, ticket_id: int) -> TicketOut:
    row = await trajectes_repo.get_ticket(user_id, ticket_id)
    if row is None:
        raise TicketNotFound(ticket_id)
    now = now_local()
    states = await trajectes_repo.live_states([row.trip_id]) if runs_today(row, now) else {}
    state = states.get(row.trip_id)
    return ticket_out(row, state, "anterior" if has_arrived(row, state, now) else "proper")


async def delete_ticket(user_id: int, ticket_id: int) -> None:
    if not await trajectes_repo.delete_ticket(user_id, ticket_id):
        raise TicketNotFound(ticket_id)
    await trajectes_repo.cancel_reminder(ticket_id)


# --- Avisos abans de sortir (RF-07) -------------------------------------------------------

REMIND_DEFAULT_MIN = 15
AVISOS_RESULTS = 10


async def schedule_reminder(ticket_id: int, departure_at: datetime | None, remind_min: int) -> None:
    """Programa l'avís remind_min minuts abans de sortir (o de seguida, si ja hi som a sobre).

    Si el tren ja ha sortit o no es vol avís (0 min), no es programa res.
    """
    now = now_local()
    if departure_at is None or remind_min <= 0 or departure_at <= now:
        return
    when = max(departure_at - timedelta(minutes=remind_min), now)
    await trajectes_repo.schedule_reminder(ticket_id, int(when.timestamp() * 1000))


async def list_avisos(user_id: int) -> list[AvisOut]:
    return [AvisOut(**a) for a in await trajectes_repo.recent_avisos(user_id, AVISOS_RESULTS)]


# --- Trajectes habituals (RF-07) -------------------------------------------------------

HABITUAL_DAYS_AHEAD = 1  # el tren de cada habitual es posa a la cartera avui i demà


class NoTrainAtThatTime(Exception):
    """Cap dels dies triats no surt cap tren d'aquest trajecte a aquella hora."""


class HabitualNotFound(Exception):
    """No existeix o és d'un altre usuari."""


def habitual_out(row: trajectes_repo.HabitualRow) -> HabitualOut:
    return HabitualOut(
        id=row.id,
        origin=StationRef(stop_id=row.origin_id, name=row.origin_name),
        destination=StationRef(stop_id=row.destination_id, name=row.destination_name),
        departure=row.departure.strftime("%H:%M"),
        weekdays=sorted(row.weekdays),
        remind_min=row.remind_min,
    )


async def train_at(origin: str, destination: str, day: date, departure: time) -> TripOptionOut | None:
    """El tren que surt de l'origen exactament a aquella hora aquell dia, si n'hi ha."""
    trips = await find_trips(origin, destination, day, departure, 1)
    if trips and trips[0].departure == departure.strftime("%H:%M"):
        return trips[0]
    return None


async def materialize_habituals(user_id: int, force: bool = False) -> None:
    """Posa a la cartera el tren d'avui i el de demà de cada habitual que toqui.

    Cada dia d'un habitual es marca a habitual_days encara que aquell dia no hi hagi tren (festius):
    així no es torna a buscar, i si l'usuari treu el bitllet de la cartera no hi torna a aparèixer.

    Es fa un sol cop al dia per usuari (marca user:{id}:habituals:{dia} a Redis): la Cartera es
    refresca cada 30 s i el job app.jobs.habituals passa cada 10 min, i no cal tornar-ho a mirar.
    force=True quan l'usuari acaba de crear o canviar un habitual.
    """
    today = now_local().date()
    if not force and await trajectes_repo.habituals_done(user_id, today):
        return
    for offset in range(HABITUAL_DAYS_AHEAD + 1):
        day = today + timedelta(days=offset)
        for habitual in await trajectes_repo.pending_habituals(user_id, day):
            train = await train_at(habitual.origin_id, habitual.destination_id, day, habitual.departure)
            if train is not None:
                ticket_id = await trajectes_repo.create_habitual_ticket(
                    user_id, habitual.id, train.trip_id, train.service_date, habitual.origin_id, habitual.destination_id
                )
                if ticket_id is not None:
                    await schedule_reminder(ticket_id, train.departure_at, habitual.remind_min)
            await trajectes_repo.mark_habitual_day(habitual.id, day)
    await trajectes_repo.mark_habituals_done(user_id, today)


async def list_habituals(user_id: int) -> list[HabitualOut]:
    return [habitual_out(row) for row in await trajectes_repo.list_habituals(user_id)]


async def check_train_runs(origin: str, destination: str, departure: time, weekdays: list[int]) -> None:
    """Algun dels dies triats (en les properes 2 setmanes) ha de sortir un tren a aquella hora."""
    today = now_local().date()
    days = [today + timedelta(days=i) for i in range(NEXT_TRIP_DAYS)]
    for day in (d for d in days if d.weekday() in weekdays):
        if await train_at(origin, destination, day, departure) is not None:
            return
    raise NoTrainAtThatTime


async def create_habitual(user_id: int, data: HabitualIn) -> HabitualOut:
    weekdays = sorted(set(data.weekdays))
    await check_train_runs(data.origin_stop_id, data.destination_stop_id, data.departure, weekdays)
    habitual_id = await trajectes_repo.create_habitual(
        user_id, data.origin_stop_id, data.destination_stop_id, data.departure, weekdays, data.remind_min
    )
    await materialize_habituals(user_id, force=True)
    created = [h for h in await trajectes_repo.list_habituals(user_id) if h.id == habitual_id]
    return habitual_out(created[0])


async def remove_upcoming_habitual_tickets(
    user_id: int, habitual_id: int, keep_weekdays: list[int] | None = None
) -> list[int]:
    """Treu de la cartera els bitllets de l'habitual que encara no han sortit (i els seus avisos).

    keep_weekdays: els dels dies que es queden no es toquen (quan s'edita l'habitual). Sense: tots
    (quan s'esborra). Els que ja han sortit es queden a "Anteriors" amb el seu retard final.
    """
    now = now_local()
    removed = [
        ticket_id
        for ticket_id, service_date, departure_s in await trajectes_repo.habitual_tickets_from(
            habitual_id, now.date() - timedelta(days=1)
        )
        if at(service_date, departure_s) > now
        and (keep_weekdays is None or service_date.weekday() not in keep_weekdays)
    ]
    await trajectes_repo.delete_tickets(user_id, removed)
    for ticket_id in removed:
        await trajectes_repo.cancel_reminder(ticket_id)
    return removed


async def update_habitual(user_id: int, habitual_id: int, data: HabitualPatch) -> HabitualOut:
    """Canvia els dies i/o l'avís.

    - Dies nous: el seu tren d'avui o de demà es posa a la cartera de seguida (materialize).
    - Dies que es treuen: els seus bitllets que encara no han sortit es treuen de la cartera.
    - Avís nou: es tornen a programar els avisos dels bitllets que ja ha posat i encara han de sortir.
    """
    current = await trajectes_repo.get_habitual(user_id, habitual_id)
    if current is None:
        raise HabitualNotFound(habitual_id)
    weekdays = sorted(set(data.weekdays)) if data.weekdays is not None else sorted(current.weekdays)
    remind_min = data.remind_min if data.remind_min is not None else current.remind_min
    if weekdays != sorted(current.weekdays):
        await check_train_runs(current.origin_id, current.destination_id, current.departure, weekdays)
    await trajectes_repo.update_habitual(user_id, habitual_id, weekdays, remind_min)

    if weekdays != sorted(current.weekdays):
        await remove_upcoming_habitual_tickets(user_id, habitual_id, keep_weekdays=weekdays)
        await trajectes_repo.unmark_habitual_days(habitual_id, now_local().date(), weekdays)

    if remind_min != current.remind_min:
        for ticket_id, service_date, departure_s in await trajectes_repo.habitual_tickets_from(
            habitual_id, now_local().date() - timedelta(days=1)
        ):
            await trajectes_repo.cancel_reminder(ticket_id)
            await schedule_reminder(ticket_id, at(service_date, departure_s), remind_min)
    await materialize_habituals(user_id, force=True)
    updated = await trajectes_repo.get_habitual(user_id, habitual_id)
    return habitual_out(updated)  # type: ignore[arg-type]


async def delete_habitual(user_id: int, habitual_id: int) -> None:
    """Treu l'habitual i els seus bitllets que encara no han sortit. Els anteriors es queden."""
    if await trajectes_repo.get_habitual(user_id, habitual_id) is None:
        raise HabitualNotFound(habitual_id)
    await remove_upcoming_habitual_tickets(user_id, habitual_id)
    await trajectes_repo.delete_habitual(user_id, habitual_id)
