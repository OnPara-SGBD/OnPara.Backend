"""Bloc 4 · "Sota el capó": WebSocket /ws/redis, per als administradors i el compte de demo.

Envia a la pantalla /admin/redis de l'app:
- {"type": "hello", "services": {...}}         qui és qui (servei de docker-compose -> nom)
- {"type": "events", "events": [...]}          les ordres que ha rebut Redis, una a una (per al mapa)
- {"type": "stories", "stories": [...]}        les mateixes ordres agrupades en "què ha passat a l'app"
- {"type": "overview", ...}                    les xifres de cada estructura, cada 2 s
- {"type": "compare", ...}                     el resultat de "Per què Redis" (quan l'app el demana)

L'app hi pot enviar {"type": "compare", "size": 100000} per fer la comparació amb PostgreSQL.
El navegador no pot posar capçaleres a un WebSocket: el token va a l'adreça (?token=...).
"""

import asyncio
import contextlib
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from redis.asyncio import Redis

from app.config import settings
from app.repositories import usuaris_repo
from app.repositories.pg_repo import pool
from app.services import monitor
from app.services.monitor_stories import Lookup, StoryBuilder, describe
from app.services import usuaris as usuaris_service

router = APIRouter()
log = logging.getLogger(__name__)

FLUSH_S = 0.15        # cada quant s'envien les ordres acumulades
OVERVIEW_S = 2.0      # cada quant s'envien les xifres
MAX_QUEUED = 400      # si Redis va molt atrafegat, la resta es compta però no s'envia
COMPARE_SIZES = {10_000, 100_000, 300_000}


async def _usernames(ids: list[int]) -> dict[int, str]:
    return {i: s.username for i, s in (await usuaris_repo.get_user_summaries(ids)).items()}


async def _report_author_pg(report_id: str) -> str | None:
    if not report_id.isdigit():
        return None
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "SELECT u.username FROM reports r JOIN users u ON u.id = r.user_id WHERE r.id = %s", (int(report_id),)
        )
        row = await cur.fetchone()
    return row[0] if row else None


@router.websocket("/ws/redis")
async def redis_monitor_ws(websocket: WebSocket, token: str = "") -> None:
    try:
        user = await usuaris_service.user_from_token(token)
    except (usuaris_service.InvalidToken, usuaris_service.BlockedUser):
        await websocket.close(code=4401)
        return
    if not monitor.can_watch(user.role, user.username):
        await websocket.close(code=4403)
        return
    await websocket.accept()

    services = monitor.resolve_services()
    # Una connexió per a MONITOR (no pot fer res més) i una altra per a les xifres i la comparació.
    # Les ordres d'aquesta segona connexió no s'ensenyen, perquè taparien les de l'app.
    monitor_client = Redis.from_url(settings.redis_url, decode_responses=True)
    side = Redis.from_url(settings.redis_url, decode_responses=True, single_connection_client=True)
    side_addr = (await side.client_info()).get("addr")

    outbox: asyncio.Queue[dict] = asyncio.Queue()
    pending: list[dict] = []
    builder = StoryBuilder()

    async def report_author(report_id: str) -> str | None:
        return await side.hget(f"incident:{report_id}", "alias") or await _report_author_pg(report_id)

    async def station_name(stop_id: str) -> str | None:
        return await side.hget(f"station:{stop_id}", "name")

    lookup = Lookup(usuaris_repo.get_trips_info, _usernames, report_author, station_name)
    dropped = 0
    comparing = asyncio.Lock()

    await outbox.put({"type": "hello", "services": {name: monitor.SERVICES[name] for name in services.values()}})

    async def read_monitor() -> None:
        nonlocal dropped
        while True:
            try:
                async with monitor_client.monitor() as m:
                    while True:
                        line = await m.connection.read_response()
                        parsed = monitor.parse_monitor_line(line if isinstance(line, str) else line.decode())
                        if parsed is None:
                            continue
                        when, addr, argv = parsed
                        if addr == side_addr:
                            continue
                        client = services.get(addr.rsplit(":", 1)[0], "altres")
                        event = monitor.classify(when, client, argv)
                        if event is None:
                            continue
                        if client != "redisinsight":
                            builder.add(event, argv)
                        if len(pending) < MAX_QUEUED:
                            pending.append(monitor.event_dict(event))
                        else:
                            dropped += 1
            except (ValueError, ConnectionError, OSError) as error:
                # Una ordre enorme (més de 64 KB) o una desconnexió: es torna a engegar MONITOR
                log.warning("MONITOR s'ha tallat (%r); es torna a connectar", error)
                dropped += 1
                await asyncio.sleep(0.3)

    async def flush() -> None:
        nonlocal dropped
        while True:
            await asyncio.sleep(FLUSH_S)
            if pending or dropped:
                await outbox.put({"type": "events", "events": pending.copy(), "dropped": dropped})
                pending.clear()
                dropped = 0
            stories = []
            for items in builder.take_ready(time.time()):
                try:
                    stories.append(await describe(items, lookup))
                except Exception:
                    log.exception("No s'ha pogut explicar una acció")
            if stories:
                await outbox.put({"type": "stories", "stories": stories})

    async def send_overview() -> None:
        while True:
            if not comparing.locked():
                try:
                    await outbox.put({"type": "overview", **await monitor.overview(side, _usernames)})
                except Exception:
                    log.exception("No s'han pogut llegir les xifres de Redis")
            await asyncio.sleep(OVERVIEW_S)

    async def run_compare(size: int) -> None:
        async with comparing:
            await outbox.put({"type": "compare_started", "size": size})
            try:
                result = await monitor.compare(side, pool, size)
                await outbox.put({"type": "compare", **result})
            except Exception:
                log.exception("Ha fallat la comparació")
                await outbox.put({"type": "compare_error"})

    async def receive() -> None:
        tasks: set[asyncio.Task] = set()
        while True:
            try:
                message = json.loads(await websocket.receive_text())
            except ValueError:
                continue
            if message.get("type") == "compare" and not comparing.locked():
                size = message.get("size") if message.get("size") in COMPARE_SIZES else 100_000
                task = asyncio.create_task(run_compare(size))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

    async def send() -> None:
        while True:
            await websocket.send_text(json.dumps(await outbox.get()))

    tasks = [asyncio.create_task(job()) for job in (read_monitor, flush, send_overview, receive, send)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            error = task.exception()
            if error and not isinstance(error, WebSocketDisconnect):
                log.warning("Sota el capó s'ha aturat: %r", error)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await monitor_client.aclose()
        with contextlib.suppress(Exception):
            await side.aclose()
        with contextlib.suppress(Exception):
            await websocket.close()
