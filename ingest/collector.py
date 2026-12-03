"""Recol·lector (bloc 1 · RT-07, RD-01, RD-13): llegeix Renfe cada 30 s i ho escriu a stream:feed.

A cada volta:
1. Baixa els tres feeds GTFS-RT de Renfe (retards, posicions i avisos) i es queda amb Rodalies.
2. Per cada tren, XADD stream:feed d'un trip_update i, si en té la posició, d'un vehicle_position.
3. Els trens que hi eren a la volta anterior i ja no hi són: SDIFF amb trains:seen. Només
   s'han acabat (trip_update amb status "finalitzat") si, segons l'horari (PostgreSQL) i
   l'últim retard, ja són a prop de l'última parada. Renfe deixa de publicar alguns trens fins
   a mitja hora abans d'arribar (2026-12-03: un R11 Sils -> Girona va desaparèixer a les 19:37 i
   arribava a les 20:10); aquests es tornen a mirar a cada volta fins que toca.
4. Cada avís nou de Renfe sobre una línia de Catalunya, un sol cop (SADD alerts:seen).
5. SET ingest:heartbeat: l'hora de l'última volta, perquè es vegi que la ingesta va.

Si Renfe no respon, la volta no escriu res i es torna a provar a la següent: l'app continua
mostrant l'última dada que va arribar, amb la seva antiguitat (RNF-06).

S'executa com el servei "ingest" del docker-compose.
"""

import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import psycopg
import redis
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as gtfs

from common.config import (
    DATABASE_URL,
    POLL_SECONDS,
    REDIS_URL,
    RENFE_ALERTS_URL,
    RENFE_TRIP_UPDATES_URL,
    RENFE_VEHICLE_POSITIONS_URL,
    RODALIES_TRIP_PREFIX,
    STREAM_MAXLEN,
)

log = logging.getLogger("collector")

FEED_KEY = "stream:feed"
SEEN_KEY = "trains:seen"            # trens de la volta anterior (Set)
SEEN_NEW_KEY = "trains:seen:nova"   # els d'aquesta volta, abans de substituir-la
ALERTS_SEEN_KEY = "alerts:seen"     # avisos de Renfe ja enviats (Set)
ALERTS_SEEN_TTL = 24 * 3600
HEARTBEAT_KEY = "ingest:heartbeat"
NO_STOP = "00000"                   # Renfe fa servir aquest stop_id quan no sap la parada
MADRID = ZoneInfo("Europe/Madrid")
ENDED_MARGIN = timedelta(minutes=10)  # un tren que desapareix a menys de 10 min del final, ha acabat

# "5136J25601R1" -> "R1". La lletra del mig ("X", "J"...) canvia amb cada versió de l'horari.
_TRIP_ROUTE = re.compile(r"^\d{4}[A-Z]\d+([A-Z]\w*)$")
_ALERT_ROUTE = re.compile(r"^\d+T\d+([A-Z]\w*)$")   # "51T0185R4"    -> "R4"


# --- Llegir el feed de Renfe (funcions pures: es poden provar sense Redis) ---------

def route_of_trip(trip_id: str) -> str:
    match = _TRIP_ROUTE.match(trip_id)
    return match.group(1) if match else ""


def route_of_alert(route_id: str) -> str:
    match = _ALERT_ROUTE.match(route_id)
    return match.group(1) if match else ""


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(blob: bytes) -> gtfs.FeedMessage:
    message = gtfs.FeedMessage()
    message.ParseFromString(blob)
    return message


@dataclass
class Train:
    """El que diuen els dos feeds de Renfe d'un mateix tren, ajuntat."""

    trip_id: str
    status: str = "en_curs"            # en_curs o cancellat
    delay_s: int | None = None
    stop_id: str | None = None         # parada del retard (feed de retards)
    lat: float | None = None
    lon: float | None = None
    position_stop_id: str | None = None  # parada de la posició (feed de posicions)
    current_status: str | None = None  # STOPPED_AT, INCOMING_AT o IN_TRANSIT_TO
    position_ts: int | None = None

    @property
    def route(self) -> str:
        return route_of_trip(self.trip_id)

    @property
    def next_stop_id(self) -> str | None:
        """La propera parada: la del retard (trip_updates).

        Comprovat amb l'horari el 2026-12-03 (123 trens de 123): la parada de la posició
        (vehicle_positions) és sempre l'última estació per on ha passat el tren, sigui
        STOPPED_AT, INCOMING_AT o IN_TRANSIT_TO, i la del retard és la següent de l'horari.
        Només si no hi ha retard es fa servir la de la posició.
        """
        return self.stop_id or self.position_stop_id


def build_trains(trip_updates: gtfs.FeedMessage, positions: gtfs.FeedMessage,
                 prefix: str = RODALIES_TRIP_PREFIX) -> dict[str, Train]:
    """{trip_id: Train} dels trens de Rodalies, ajuntant els dos feeds."""
    trains: dict[str, Train] = {}

    for entity in trip_updates.entity:
        if not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        trip_id = update.trip.trip_id
        if not trip_id.startswith(prefix):
            continue
        train = trains.setdefault(trip_id, Train(trip_id))
        if update.trip.schedule_relationship == gtfs.TripDescriptor.CANCELED:
            train.status = "cancellat"
            continue
        first = update.stop_time_update[0] if update.stop_time_update else None
        if update.HasField("delay"):
            train.delay_s = update.delay
        elif first is not None and first.HasField("arrival") and first.arrival.HasField("delay"):
            train.delay_s = first.arrival.delay
        if first is not None and first.stop_id and first.stop_id != NO_STOP:
            train.stop_id = first.stop_id

    for entity in positions.entity:
        if not entity.HasField("vehicle"):
            continue
        vehicle = entity.vehicle
        trip_id = vehicle.trip.trip_id
        if not trip_id.startswith(prefix):
            continue
        train = trains.setdefault(trip_id, Train(trip_id))
        if vehicle.HasField("position"):
            # Renfe la dona en float de 32 bits: a partir del 6è decimal és soroll. 5 decimals ≈ 1 m
            train.lat = round(vehicle.position.latitude, 5)
            train.lon = round(vehicle.position.longitude, 5)
        if vehicle.stop_id and vehicle.stop_id != NO_STOP:
            train.position_stop_id = vehicle.stop_id
        if vehicle.HasField("current_status"):
            train.current_status = gtfs.VehiclePosition.VehicleStopStatus.Name(vehicle.current_status)
        if vehicle.HasField("timestamp"):
            train.position_ts = vehicle.timestamp

    return trains


def train_events(train: Train, feed_ts: int) -> list[dict[str, str]]:
    """Els events de stream:feed d'un tren (vegeu KEYS.md). Mai hi va cap camp buit."""
    update = {"type": "trip_update", "trip_id": train.trip_id, "route": train.route,
              "status": train.status, "ts": iso(feed_ts)}
    if train.status != "cancellat":
        if train.delay_s is not None:
            update["delay_s"] = str(train.delay_s)
        if train.stop_id:
            update["stop_id"] = train.stop_id
        if train.next_stop_id:
            update["next_stop_id"] = train.next_stop_id
    events = [update]

    if train.lat is not None and train.lon is not None and train.status != "cancellat":
        position = {"type": "vehicle_position", "trip_id": train.trip_id, "route": train.route,
                    "lat": str(train.lat), "lon": str(train.lon), "status": train.status,
                    "ts": iso(train.position_ts or feed_ts)}
        if train.position_stop_id:
            position["stop_id"] = train.position_stop_id
        if train.current_status:
            position["current_status"] = train.current_status
        events.append(position)
    return events


def finished_event(trip_id: str, now_ts: int) -> dict[str, str]:
    return {"type": "trip_update", "trip_id": trip_id, "route": route_of_trip(trip_id),
            "status": "finalitzat", "ts": iso(now_ts)}


def alert_text(alert: gtfs.Alert) -> str:
    """El text de l'avís, en català si n'hi ha.

    Renfe hi posa dues traduccions, castellà i català, totes dues marcades "es" (2026-12-02):
    la catalana és la segona.
    """
    translations = list(alert.description_text.translation) or list(alert.header_text.translation)
    if not translations:
        return ""
    catalan = [t for t in translations if t.language == "ca"]
    chosen = catalan[0] if catalan else translations[-1]
    return " ".join(chosen.text.split())


def alert_events(alerts: gtfs.FeedMessage, route_prefix: str = "51") -> list[tuple[str, list[dict[str, str]]]]:
    """[(id de l'avís, [un event per línia de Catalunya afectada])]."""
    result = []
    for entity in alerts.entity:
        if not entity.HasField("alert"):
            continue
        routes = sorted({
            route_of_alert(informed.route_id)
            for informed in entity.alert.informed_entity
            if informed.route_id.startswith(route_prefix) and route_of_alert(informed.route_id)
        })
        text = alert_text(entity.alert)
        if not routes or not text:
            continue
        periods = entity.alert.active_period
        start = periods[0].start if periods and periods[0].start else int(time.time())
        result.append((entity.id, [
            {"type": "alert", "trip_id": "", "route": route, "alert_id": entity.id, "text": text, "ts": iso(start)}
            for route in routes
        ]))
    return result


# --- Escriure a Redis ------------------------------------------------------------------

def replace_seen(r: redis.Redis, trip_ids: set[str]) -> set[str]:
    """Substitueix trains:seen pels trens d'ara i retorna els que ja no hi són.

    En una transacció: els d'ara a una clau temporal, SDIFF amb la de la volta anterior
    i RENAME de la temporal. Ningú no veu mai trains:seen a mitges.
    """
    pipe = r.pipeline(transaction=True)
    pipe.delete(SEEN_NEW_KEY)
    if trip_ids:
        pipe.sadd(SEEN_NEW_KEY, *trip_ids)
    pipe.sdiff(SEEN_KEY, SEEN_NEW_KEY)
    if trip_ids:
        pipe.rename(SEEN_NEW_KEY, SEEN_KEY)
    else:
        pipe.delete(SEEN_KEY)
    results = pipe.execute()
    return set(results[2 if trip_ids else 1])


# --- Quan un tren desaparegut ha acabat de debò ---------------------------------------

def scheduled_end(service_date: date, end_s: int) -> datetime:
    """L'hora d'arribada a l'última parada (GTFS pot passar de 24 h: trens de després de mitjanit)."""
    midnight = datetime(service_date.year, service_date.month, service_date.day, tzinfo=MADRID)
    return midnight + timedelta(seconds=end_s)


def has_ended(end_at: datetime | None, delay_s: int | None, now: datetime) -> bool:
    """Si un tren que ja no és al feed ha acabat: ja és (gairebé) l'hora d'arribar, amb el retard.

    Si no és a l'horari (end_at None) no es pot saber: es dona per acabat, com sempre.
    """
    if end_at is None:
        return True
    return end_at + timedelta(seconds=max(delay_s or 0, 0)) - ENDED_MARGIN <= now


class Schedule:
    """L'hora d'arribada de cada tren a l'última parada, de l'horari de PostgreSQL."""

    def __init__(self, dsn: str = DATABASE_URL):
        self.dsn = dsn
        self.conn: psycopg.Connection | None = None

    def ends(self, trip_ids: list[str]) -> dict[str, datetime]:
        if not trip_ids:
            return {}
        if self.conn is None or self.conn.closed:
            self.conn = psycopg.connect(self.dsn, autocommit=True, connect_timeout=5)
        # Cada trip_id de Renfe és d'un sol dia (5136J = el dijous 3): el seu calendari té una data
        rows = self.conn.execute(
            """
            SELECT t.trip_id, c.start_date, extract(epoch FROM max(st.arrival_time))::int
              FROM trips t
              JOIN calendar c   ON c.service_id = t.service_id
              JOIN stop_times st ON st.trip_id = t.trip_id
             WHERE t.trip_id = ANY(%s)
             GROUP BY t.trip_id, c.start_date
            """,
            (trip_ids,),
        ).fetchall()
        return {trip_id: scheduled_end(day, end_s) for trip_id, day, end_s in rows}


def finished_trains(r: redis.Redis, gone: set[str], schedule: Schedule, now: datetime) -> set[str]:
    """Dels trens que ja no són al feed, els que han acabat de debò (vegeu has_ended)."""
    if not gone:
        return set()
    try:
        ends = schedule.ends(sorted(gone))
    except psycopg.Error as exc:  # sense horari no es pot saber: es fa com abans
        log.warning("No s'ha pogut consultar l'horari per als trens desapareguts: %s", exc)
        schedule.conn = None
        return set(gone)
    delays = {trip_id: r.hget(f"train:{trip_id}", "delay_s") for trip_id in gone}
    return {
        trip_id for trip_id in gone
        if has_ended(ends.get(trip_id), int(float(delays[trip_id])) if delays[trip_id] else None, now)
    }


def fetch(client: httpx.Client, url: str) -> gtfs.FeedMessage:
    response = client.get(url)
    response.raise_for_status()
    return parse(response.content)


def collect_once(r: redis.Redis, client: httpx.Client, schedule: Schedule) -> dict[str, int]:
    """Una volta sencera. Llança una excepció (i no escriu res) si Renfe no respon."""
    trip_updates = fetch(client, RENFE_TRIP_UPDATES_URL)
    positions = fetch(client, RENFE_VEHICLE_POSITIONS_URL)
    try:
        alerts = fetch(client, RENFE_ALERTS_URL)
    except (httpx.HTTPError, DecodeError) as exc:  # sense avisos, la resta continua sent útil
        log.warning("No s'han pogut llegir els avisos de Renfe: %s", exc)
        alerts = gtfs.FeedMessage()

    feed_ts = trip_updates.header.timestamp or int(time.time())
    trains = build_trains(trip_updates, positions)

    # Un sol viatge a Redis per a tots els XADD (pipeline sense transacció)
    pipe = r.pipeline(transaction=False)
    count = 0
    for train in trains.values():
        for event in train_events(train, feed_ts):
            pipe.xadd(FEED_KEY, event, maxlen=STREAM_MAXLEN, approximate=True)
            count += 1
    pipe.execute()

    gone = replace_seen(r, set(trains))
    finished = finished_trains(r, gone, schedule, datetime.now(MADRID))
    waiting = gone - finished
    if waiting:  # han desaparegut abans d'hora: es tornen a mirar a la volta següent
        r.sadd(SEEN_KEY, *waiting)
    for trip_id in sorted(finished):
        r.xadd(FEED_KEY, finished_event(trip_id, int(time.time())), maxlen=STREAM_MAXLEN, approximate=True)

    new_alerts = 0
    for alert_id, events in alert_events(alerts):
        if r.sadd(ALERTS_SEEN_KEY, alert_id):  # 1: la primera vegada que el veiem
            new_alerts += 1
            for event in events:
                r.xadd(FEED_KEY, event, maxlen=STREAM_MAXLEN, approximate=True)
    r.expire(ALERTS_SEEN_KEY, ALERTS_SEEN_TTL)

    r.set(HEARTBEAT_KEY, iso(int(time.time())), ex=90)
    return {"trens": len(trains), "events": count, "finalitzats": len(finished), "desapareguts_abans_d_hora": len(waiting),
            "avisos_nous": new_alerts}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # una línia per volta, no una per petició
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    schedule = Schedule()
    log.info("Recol·lector en marxa: Renfe -> %s cada %s s", FEED_KEY, POLL_SECONDS)
    with httpx.Client(timeout=15, follow_redirects=True) as client:
        while True:
            started = time.monotonic()
            try:
                counts = collect_once(r, client, schedule)
                log.info("Volta feta: %s", ", ".join(f"{v} {k}" for k, v in counts.items()))
            except (httpx.HTTPError, DecodeError) as exc:  # Renfe no respon o envia una cosa estranya
                log.warning("Renfe no respon (%s): es torna a provar d'aquí %s s", exc, POLL_SECONDS)
            except redis.RedisError as exc:
                log.warning("Redis no respon (%s): es torna a provar d'aquí %s s", exc, POLL_SECONDS)
            time.sleep(max(1.0, POLL_SECONDS - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
