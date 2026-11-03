"""Recol·lector: llegeix el feed de Renfe i n'escriu cada canvi a stream:feed.

De moment només fa el bucle i marca a Redis que està viu (ingest:heartbeat),
perquè es vegi que la ingesta funciona. Pendent (persona 1):

- Descarregar trip_updates, vehicle_positions i alerts de Renfe (RT-07).
- Per cada tren, afegir un event a stream:feed amb XADD ... MAXLEN ~ (RD-01, RD-13).
"""

import time
from datetime import datetime, timezone

import redis

from common.config import POLL_SECONDS, REDIS_URL


def main() -> None:
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    print(f"Recol·lector en marxa: una volta cada {POLL_SECONDS} s", flush=True)
    while True:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # TODO: llegir el feed de Renfe i fer XADD a stream:feed
        r.set("ingest:heartbeat", now, ex=90)
        print(f"{now} · volta feta (feed de Renfe pendent d'implementar)", flush=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
