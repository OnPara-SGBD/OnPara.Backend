"""Bloc 4 · Bucle per llegir un stream amb un consumer group (el fan servir history i reputation).

1. Crea el consumer group si no existeix (XGROUP CREATE ... MKSTREAM).
2. Primer torna a processar els events pendents d'aquest consumidor (XREADGROUP ... 0):
   són els que va llegir abans de caure i no va arribar a confirmar (RNF-05).
3. Després llegeix els events nous (XREADGROUP ... >) i, per cadascun, crida handle()
   i el confirma amb XACK. Si handle() falla, no es confirma i es tornarà a provar.

El client de Redis s'ha de crear amb un socket_timeout més llarg que block_ms (redis-py 8
en posa 5 s per defecte, el mateix que el BLOCK): els workers fan servir redis_client().
"""

import logging
from collections.abc import Callable

import redis

log = logging.getLogger(__name__)


def redis_client(url: str) -> redis.Redis:
    """Client per als workers: el XREADGROUP espera fins a 5 s, així que el socket n'ha d'aguantar més."""
    return redis.Redis.from_url(url, decode_responses=True, socket_timeout=30)


def consume(
    r: redis.Redis,
    stream: str,
    group: str,
    consumer: str,
    handle: Callable[[dict[str, str]], None],
    *,
    idle: Callable[[], None] | None = None,
    block_ms: int = 5000,
    count: int = 100,
) -> None:
    try:
        r.xgroup_create(stream, group, id="0", mkstream=True)  # id 0: també els events antics
        log.info("Consumer group %s creat a %s", group, stream)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    last_id = "0"  # primer, els pendents
    while True:
        try:
            response = r.xreadgroup(group, consumer, {stream: last_id}, count=count, block=block_ms)
        except redis.TimeoutError:
            # Si el client té un socket_timeout més curt que el BLOCK, salta abans que Redis
            # respongui "res de nou". No és cap error: es torna a esperar.
            response = None
        entries = response[0][1] if response else []
        if last_id != ">" and not entries:
            last_id = ">"  # ja no queden pendents: ara els nous
        for entry_id, fields in entries:
            try:
                handle(fields)
            except Exception:
                log.exception("Error processant %s %s: es tornarà a provar", stream, entry_id)
            else:
                r.xack(stream, group, entry_id)
            if last_id != ">":
                last_id = entry_id
        if idle:
            idle()
