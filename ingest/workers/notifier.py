# Worker de notificacions: llegeix stream:feed i avisa per Pub/Sub quan canvia un tren

import json
import logging
import os

import redis

from common.config import REDIS_URL
from workers._group import consume, redis_client

log = logging.getLogger("notifier")

STREAM = "stream:feed"
GROUP = "notifier"


def handle_event(
    r: redis.Redis,
    fields: dict[str, str],
    last_seen: dict[str, tuple[str | None, str | None]],
) -> bool:
    trip_id = fields.get("trip_id", "").strip()
    event_type = fields.get("type", "")
    if not trip_id:
        return False

    if event_type == "alert":
        text = fields.get("text", "").strip()
        if not text:
            return False
        payload = json.dumps({"type": "alert", "trip_id": trip_id, "text": text}, ensure_ascii=False)
        r.publish(f"trip:{trip_id}", payload)
        log.info("Alerta publicada a trip:%s", trip_id)
        return True

    # Nomes avisem quan canvia el retard o l'estat (p. ex. cancel·lacions)
    if event_type != "trip_update" and fields.get("status") != "cancellat":
        return False

    delay_s = fields.get("delay_s")
    status = fields.get("status")
    state = (delay_s, status)

    if last_seen.get(trip_id) == state:
        return False
    last_seen[trip_id] = state

    train = r.hgetall(f"train:{trip_id}")
    train["trip_id"] = trip_id
    if fields.get("route"):
        train["route"] = fields["route"]
    if status:
        train["status"] = status
    if delay_s is not None:
        train["delay_s"] = delay_s
    if fields.get("ts"):
        train["updated_at"] = fields["ts"]

    payload = json.dumps({"type": "estat", "train": train}, ensure_ascii=False)
    r.publish(f"trip:{trip_id}", payload)
    log.info("Avis publicat a trip:%s (status=%s delay_s=%s)", trip_id, status, delay_s)
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    r = redis_client(REDIS_URL)
    last_seen: dict[str, tuple[str | None, str | None]] = {}
    consumer = os.getenv("HOSTNAME", "notifier-1")
    log.info("Worker d'avisos en marxa: %s -> Pub/Sub trip:{trip_id}", STREAM)
    consume(r, STREAM, GROUP, consumer, lambda event: handle_event(r, event, last_seen))


if __name__ == "__main__":
    main()
