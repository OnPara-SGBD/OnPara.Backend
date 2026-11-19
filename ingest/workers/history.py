"""Worker d'històric (bloc 4 · RF-37).

Llegeix stream:feed amb el consumer group "history" i, per cada actualització de
retard d'un tren, guarda:
- a Redis Time Series, ts:delay:{trip_id}: el retard (en segons) a cada moment.
  Amb TS.RANGE ... AGGREGATION max d'un dia es treu el retard màxim de cada dia
  (ho fa GET /trains/{trip_id}/stats).
- a PostgreSQL, stop_delays: l'últim retard conegut per tren, dia i parada.

S'executa com un servei del docker-compose (history).
"""

import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
import redis

from common.config import DATABASE_URL, REDIS_URL
from workers._group import consume

log = logging.getLogger("history")

RETENTION_MS = 90 * 24 * 3600 * 1000  # 90 dies d'històric
MADRID = ZoneInfo("Europe/Madrid")


def ts_key(trip_id: str) -> str:
    return f"ts:delay:{trip_id}"


def save_delay(r: redis.Redis, pg: psycopg.Connection, event: dict[str, str]) -> None:
    if event.get("type") != "trip_update" or not event.get("delay_s") or not event.get("trip_id"):
        return  # posicions i avisos no porten retard
    trip_id = event["trip_id"]
    when = datetime.fromisoformat(event["ts"].replace("Z", "+00:00"))
    delay_s = int(float(event["delay_s"]))

    # TS.ADD crea la sèrie el primer cop, amb retenció i etiquetes per poder-la buscar
    # amb TS.MRANGE ... FILTER kind=delay route=R11
    r.ts().add(
        ts_key(trip_id),
        int(when.timestamp() * 1000),
        delay_s,
        retention_msecs=RETENTION_MS,
        duplicate_policy="last",
        labels={"kind": "delay", "trip": trip_id, "route": event.get("route", "")},
    )

    if event.get("stop_id"):
        pg.execute(
            """
            INSERT INTO stop_delays (trip_id, service_date, stop_id, delay_seconds, recorded_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (trip_id, service_date, stop_id)
            DO UPDATE SET delay_seconds = EXCLUDED.delay_seconds, recorded_at = EXCLUDED.recorded_at
            """,
            (trip_id, when.astimezone(MADRID).date(), event["stop_id"], delay_s, when),
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    pg = psycopg.connect(DATABASE_URL, autocommit=True)
    log.info("Worker d'històric en marxa: stream:feed -> ts:delay:{trip_id}")
    consume(r, "stream:feed", "history", os.getenv("HOSTNAME", "history-1"), lambda e: save_delay(r, pg, e))


if __name__ == "__main__":
    main()
