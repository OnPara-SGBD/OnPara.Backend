"""Worker d'avisos abans de sortir (bloc 2 · RF-07).

La cua és el Sorted Set reminders:due: membre = id del bitllet de la cartera, puntuació =
quan s'ha d'avisar (ms). L'API hi posa un avís cada cop que es guarda un tren a la cartera
(a mà, escanejat o pel trajecte habitual), N minuts abans de sortir.

Cada pocs segons:
1. ZRANGEBYSCORE reminders:due -inf <ara> LIMIT 0 50: els avisos que ja toquen.
2. ZREM de cadascun: només el worker que el treu (ZREM torna 1) l'envia. Si n'hi ha dos
   d'engegats, cap avís surt dues vegades.
3. Llegeix el bitllet (PostgreSQL) i l'estat en directe del tren (train:{trip_id}, bloc 1)
   i escriu el missatge: "El teu tren surt d'aquí 15 min · porta +7 min, sortirà a les 08:12".
4. PUBLISH user:{user_id}:avisos (l'app el rep pel WebSocket /ws/avisos) i LPUSH a
   avisos:{user_id}, una llista dels últims 20 (per si l'app no estava oberta).

S'executa com un servei del docker-compose (reminders).
"""

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg
import redis

from common.config import DATABASE_URL, REDIS_URL

log = logging.getLogger("reminders")

DUE_KEY = "reminders:due"
POLL_SECONDS = 5
BATCH = 50
AVISOS_KEEP = 20
AVISOS_TTL = 2 * 24 * 3600
MADRID = ZoneInfo("Europe/Madrid")

TICKET_SQL = """
    SELECT tk.id, tk.user_id, tk.trip_id, tk.service_date, so.name, sd.name, r.short_name,
           extract(epoch FROM a.departure_time)::int
      FROM tickets tk
      JOIN stations so ON so.stop_id = tk.origin_stop_id
      JOIN stations sd ON sd.stop_id = tk.destination_stop_id
      LEFT JOIN trips t  ON t.trip_id = tk.trip_id
      LEFT JOIN routes r ON r.route_id = t.route_id
      LEFT JOIN LATERAL (SELECT departure_time FROM stop_times
                          WHERE trip_id = tk.trip_id AND stop_id = tk.origin_stop_id
                          ORDER BY stop_sequence LIMIT 1) a ON true
     WHERE tk.id = %s
"""


def departure_at(service_date: date, seconds: int) -> datetime:
    """Hora de sortida, amb les hores de més de 24:00 de l'horari de Renfe passades al dia següent."""
    return datetime.combine(service_date, datetime.min.time(), MADRID) + timedelta(seconds=seconds)


def build_aviso(ticket: dict, state: dict[str, str], now: datetime) -> dict:
    """El missatge de l'avís. ticket: id, trip_id, service_date, origin, destination, route, departure_s."""
    leaves = departure_at(ticket["service_date"], ticket["departure_s"])
    hhmm = leaves.astimezone(MADRID).strftime("%H:%M")
    trip = f"{ticket['route'] or 'Tren'} {hhmm} {ticket['origin']} → {ticket['destination']}"
    minutes = max(round((leaves - now).total_seconds() / 60), 0)
    title = f"El teu tren surt d'aquí {minutes} min" if minutes > 0 else "El teu tren surt ara"

    status = state.get("status")
    delay_s = int(float(state["delay_s"])) if state.get("delay_s") not in (None, "") else None
    if status == "cancellat":
        title, body, tone = f"El teu tren de les {hhmm} està cancel·lat", f"{trip} · busca'n un altre", "cancelled"
    elif delay_s is not None and delay_s >= 60:
        real = (leaves + timedelta(seconds=delay_s)).astimezone(MADRID).strftime("%H:%M")
        body, tone = f"{trip} · porta +{round(delay_s / 60)} min, sortirà a les {real}", "late"
    elif delay_s is not None:
        body, tone = f"{trip} · de moment va puntual", "ok"
    else:
        body, tone = f"{trip} · encara no hi ha dades en directe", "unknown"

    now_ms = int(now.timestamp() * 1000)
    return {
        "id": f"{ticket['id']}-{now_ms}",
        "ticket_id": ticket["id"],
        "trip_id": ticket["trip_id"],
        "title": title,
        "body": body,
        "tone": tone,
        "created_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def load_ticket(pg: psycopg.Connection, ticket_id: int) -> tuple[int, dict] | None:
    row = pg.execute(TICKET_SQL, (ticket_id,)).fetchone()
    if row is None or row[7] is None:
        return None  # l'han tret de la cartera o el tren ja no és a l'horari
    tid, user_id, trip_id, service_date, origin, destination, route, departure_s = row
    return user_id, {"id": tid, "trip_id": trip_id, "service_date": service_date, "origin": origin,
                     "destination": destination, "route": route, "departure_s": departure_s}


def send_due(r: redis.Redis, pg: psycopg.Connection, now: datetime) -> int:
    """Envia els avisos que ja toquen. Retorna quants n'ha enviat."""
    now_ms = int(now.timestamp() * 1000)
    sent = 0
    for member in r.zrangebyscore(DUE_KEY, "-inf", now_ms, start=0, num=BATCH):
        if r.zrem(DUE_KEY, member) == 0:
            continue  # un altre worker ja l'ha agafat
        loaded = load_ticket(pg, int(member))
        if loaded is None:
            continue
        user_id, ticket = loaded
        aviso = json.dumps(build_aviso(ticket, r.hgetall(f"train:{ticket['trip_id']}"), now), ensure_ascii=False)
        pipe = r.pipeline()
        pipe.lpush(f"avisos:{user_id}", aviso)
        pipe.ltrim(f"avisos:{user_id}", 0, AVISOS_KEEP - 1)
        pipe.expire(f"avisos:{user_id}", AVISOS_TTL)
        pipe.publish(f"user:{user_id}:avisos", aviso)
        pipe.execute()
        sent += 1
        log.info("Avís enviat a l'usuari %s pel bitllet %s", user_id, ticket["id"])
    return sent


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    log.info("Esperant avisos a %s", DUE_KEY)
    while True:
        try:
            with psycopg.connect(DATABASE_URL, autocommit=True) as pg:
                while True:
                    send_due(r, pg, datetime.now(timezone.utc))
                    time.sleep(POLL_SECONDS)
        except (psycopg.OperationalError, redis.ConnectionError) as error:
            log.warning("Sense connexió (%s); es torna a provar d'aquí 5 s", error)
            time.sleep(5)


if __name__ == "__main__":
    main()
