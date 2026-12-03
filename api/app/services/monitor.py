"""Bloc 4 · "Sota el capó": Redis en directe per a la demo.

La pantalla /admin/redis de l'app ensenya cada ordre que rep Redis, qui l'ha enviada, a quina
estructura va i per què. Funciona amb l'ordre MONITOR de Redis, que retorna una línia per cada
ordre que s'executa. MONITOR alenteix Redis, per això només està activa mentre algú té la
pantalla oberta. La poden obrir els administradors i el compte de demo (can_watch), perquè
a la presentació es pugui ensenyar amb el botó "Prova-la amb el compte de demo".

Aquí hi ha: com es llegeix i s'explica cada ordre (classify), les xifres de cada estructura
(overview) i la comparació amb PostgreSQL (compare).
"""

import random
import re
import socket
import statistics
import time
from dataclasses import asdict, dataclass

from redis.asyncio import Redis

# --- Qui envia cada ordre -----------------------------------------------------------
#
# MONITOR diu l'adreça IP de qui envia l'ordre. Dins de Docker cada servei té el seu nom,
# així que es pot saber si l'ha enviada l'API, el recol·lector o un worker.

SERVICES = {
    "api": "API",
    "ingest": "Recol·lector",
    "horari": "Càrrega de l'horari",
    "live": "Worker en directe",
    "notifier": "Worker d'avisos",
    "history": "Worker d'històric",
    "reputation": "Worker de reputació",
    "reminders": "Worker de recordatoris",
    "habituals": "Job dels habituals",
    "redisinsight": "RedisInsight",
}

# Qui pot obrir la pantalla: els administradors i el compte de demo de la presentació
DEMO_USERNAME = "demo"


def can_watch(role: str, username: str) -> bool:
    return role == "admin" or username == DEMO_USERNAME


def resolve_services() -> dict[str, str]:
    """{adreça IP: nom del servei} dels serveis de docker-compose que existeixin."""
    found = {}
    for host in SERVICES:
        try:
            found[socket.gethostbyname(host)] = host
        except OSError:
            continue  # aquest servei no està engegat (o l'API corre fora de Docker)
    return found


# --- Llegir una línia de MONITOR ----------------------------------------------------
# 1732003204.123456 [0 172.18.0.9:51234] "ZADD" "rep:ranking" "0.83" "21"

_LINE = re.compile(r'^(\d+\.\d+) \[(\d+) ([^\]]+)\] (.*)$', re.S)
_ARG = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S)


# MONITOR escriu les cometes com \" i cada byte que no és ASCII imprimible com \xHH: "Sant Celoni"
# surt bé, però "Maçanet" surt com "Ma\xc3\xa7anet". Es tornen a convertir en text.
_ESCAPE = re.compile(r'\\(x[0-9a-fA-F]{2}|.)', re.S)
_SIMPLE = {"n": "\n", "r": "\r", "t": "\t", "a": "\a", "b": "\b"}


def _unescape(raw: str) -> str:
    if "\\" not in raw:
        return raw
    out, pos = bytearray(), 0
    for match in _ESCAPE.finditer(raw):
        out += raw[pos:match.start()].encode()
        code = match.group(1)
        out += bytes([int(code[1:], 16)]) if len(code) == 3 else _SIMPLE.get(code, code).encode()
        pos = match.end()
    out += raw[pos:].encode()
    return out.decode("utf-8", errors="replace")


def parse_monitor_line(line: str) -> tuple[float, str, list[str]] | None:
    """(hora, adreça "ip:port", [ordre, arguments...]) o None si no s'entén."""
    match = _LINE.match(line)
    if not match:
        return None
    when, _db, client, rest = match.groups()
    args = [_unescape(a) for a in _ARG.findall(rest)]
    return (float(when), client, args) if args else None


# --- Explicar cada ordre ------------------------------------------------------------

@dataclass(frozen=True)
class Family:
    id: str          # el mateix id que la rajola de la pantalla
    kind: str        # stream, hash, zset, set, geo, ts, pubsub, string, search, list
    bloc: int | None


_FAMILIES: list[tuple[re.Pattern[str], Family]] = [
    (re.compile(r"^stream:feed$"), Family("stream:feed", "stream", 1)),
    (re.compile(r"^stream:reports$"), Family("stream:reports", "stream", 3)),
    (re.compile(r"^train:[^:]+$"), Family("train", "hash", 1)),
    (re.compile(r"^trains:geo$"), Family("trains:geo", "geo", 1)),
    (re.compile(r"^trip:[^:]+:reports$"), Family("trip-reports", "zset", 3)),
    (re.compile(r"^trip:[^:]+:riders$"), Family("riders", "set", 3)),
    (re.compile(r"^incident:.+$"), Family("incident", "hash", 3)),
    (re.compile(r"^ratelimit:.+$"), Family("ratelimit", "string", 3)),
    (re.compile(r"^rep:ranking$"), Family("rep:ranking", "zset", 4)),
    (re.compile(r"^rep:pending$"), Family("rep:pending", "zset", 4)),
    (re.compile(r"^ts:delay:.+$"), Family("ts", "ts", 4)),
    (re.compile(r"^ingest:heartbeat$"), Family("heartbeat", "string", 1)),
    (re.compile(r"^(trains:seen|alerts:seen)"), Family("seen", "set", 1)),
    (re.compile(r"^(idx:stations|station:)"), Family("search", "search", 2)),
    (re.compile(r"^(stations:popular|user:[^:]+:searches)$"), Family("searches", "zset", 2)),
    (re.compile(r"^(cache:|horari:versio$)"), Family("cache", "string", 2)),
    (re.compile(r"^reminders:due$"), Family("reminders:due", "zset", 2)),
    (re.compile(r"^avisos:[^:]+$"), Family("avisos", "list", 2)),
    (re.compile(r"^user:[^:]+:(counted|habituals|scans)"), Family("marks", "string", 2)),
]
_PUBSUB = Family("pubsub", "pubsub", 3)
_SERIES = Family("ts", "ts", 4)

# Ordres que no aporten res a la demo (connexió, configuració, transaccions)
_HIDDEN = {
    "PING", "INFO", "CLIENT", "HELLO", "SELECT", "COMMAND", "CONFIG", "MEMORY", "MONITOR",
    "MULTI", "EXEC", "DBSIZE", "SCAN", "TYPE", "TTL", "PTTL", "XINFO", "XLEN", "PUBSUB",
    "TS.INFO", "TS.QUERYINDEX", "AUTH", "QUIT", "RESET", "FT._LIST", "MODULE", "SLOWLOG",
    "LATENCY", "OBJECT", "FUNCTION", "SCRIPT", "ACL", "WAIT", "READONLY", "ECHO",
}

_WRITES = {
    "SET", "SETEX", "DEL", "UNLINK", "EXPIRE", "PEXPIRE", "INCR", "INCRBY", "DECR", "HSET", "HSETEX",
    "HINCRBY", "HDEL", "ZADD", "ZREM", "ZINCRBY", "ZREMRANGEBYSCORE", "SADD", "SREM", "XADD", "XACK",
    "XGROUP", "XTRIM", "XDEL", "GEOADD", "TS.ADD", "TS.MADD", "TS.CREATE", "PUBLISH", "JSON.SET",
    "FT.CREATE", "HMSET", "SETNX", "ZUNIONSTORE", "EXPIREAT", "RENAME", "LPUSH", "RPUSH", "LTRIM",
    "SDIFFSTORE", "ZREMRANGEBYRANK", "FT.DROPINDEX",
}

# Ordres per escoltar un canal: van a la rajola de Pub/Sub encara que el canal no sigui una clau
_LISTEN = {"SUBSCRIBE", "PSUBSCRIBE", "UNSUBSCRIBE", "PUNSUBSCRIBE"}

# Explicacions per (ordre, estructura). {who}: qui l'envia; {n}: un número de l'ordre.
_TEXTS: dict[tuple[str, str | None], str] = {
    ("ZADD", "rep:ranking"): "Desa la reputació nova d'un usuari. El rànquing queda ordenat sol.",
    ("ZADD", "rep:pending"): "Apunta un report a la cua per comprovar-lo més tard (la puntuació és quan).",
    ("ZREVRANK", "rep:ranking"): "Posició d'un usuari al rànquing, sense haver d'ordenar ningú.",
    ("ZREVRANGE", "rep:ranking"): "Els primers del rànquing, que ja estan ordenats.",
    ("ZRANGE", "rep:ranking"): "Els primers del rànquing, que ja estan ordenats.",
    ("ZMSCORE", "rep:ranking"): "La reputació de diversos usuaris d'una sola vegada.",
    ("ZSCORE", "rep:ranking"): "La reputació d'un usuari.",
    ("ZCARD", "rep:ranking"): "Quants viatgers hi ha al rànquing.",
    ("ZRANGE", "rep:pending"): "El worker mira quins reports ja toca comprovar.",
    ("ZRANGEBYSCORE", "rep:pending"): "El worker mira quins reports ja toca comprovar.",
    ("ZREM", "rep:pending"): "Treu el report de la cua: ja està decidit.",
    ("ZADD", "trip-reports"): "Afegeix el report a la llista del tren, ordenat per hora.",
    ("ZRANGE", "trip-reports"): "Els reports recents del tren, ja ordenats per hora.",
    ("ZREVRANGE", "trip-reports"): "Els reports recents del tren, ja ordenats per hora.",
    ("XADD", "stream:reports"): "Posa el report nou a la cua. Els workers el processaran pel seu compte.",
    ("XADD", "stream:feed"): "Posa una dada nova de Renfe a la cua per als workers.",
    ("XREADGROUP", None): "{who} demana els missatges nous de la cua per al seu grup.",
    ("XACK", None): "{who} confirma que ha acabat el missatge. Si hagués caigut, no es perdria.",
    ("XGROUP", None): "Crea el consumer group: cada worker té la seva posició a la cua.",
    ("HSET", "incident"): "Actualitza el report en directe (vots i estat).",
    ("HINCRBY", "incident"): "Suma un vot al report. És atòmic: dos vots alhora no es perden.",
    ("HGETALL", "incident"): "Llegeix tot el report d'una sola vegada.",
    ("HMGET", "incident"): "Llegeix uns quants camps del report.",
    ("HSET", "train"): "Desa l'estat en directe del tren.",
    ("HGETALL", "train"): "Llegeix tot l'estat del tren d'una sola vegada.",
    ("HMGET", "train"): "Llegeix el retard i l'estat del tren.",
    ("GEOADD", "trains:geo"): "Desa la posició del tren per al mapa.",
    ("GEOSEARCH", "trains:geo"): "Busca els trens que hi ha a prop d'un punt.",
    ("SADD", "riders"): "Apunta el viatger al tren. Un Set no repeteix ningú.",
    ("SCARD", "riders"): "Quants viatgers hi ha a bord.",
    ("INCR", "ratelimit"): "Compta els reports que ha fet l'usuari (antispam).",
    ("INCRBY", "ratelimit"): "Compta els reports que ha fet l'usuari (antispam).",
    ("TS.ADD", "ts"): "Afegeix una mostra a l'històric de retards del tren.",
    ("TS.RANGE", "ts"): "Llegeix l'històric agrupat per hores. El càlcul el fa Redis.",
    ("TS.MRANGE", "ts"): "Llegeix l'històric de tots els trens alhora, filtrant per etiqueta.",
    ("SET", "heartbeat"): "El recol·lector avisa que està viu (caduca sol en 90 s).",
    ("PUBLISH", "pubsub"): "Avisa en directe tots els mòbils que escolten {key}.",
    ("SUBSCRIBE", "pubsub"): "Un mòbil es queda escoltant el canal {key}.",
    ("SADD", "seen"): "Apunta un tren o un avís de Renfe com a vist (un Set no el repeteix).",
    ("SDIFF", "seen"): "Compara els trens d'ara amb els de la volta anterior: els que falten han acabat.",
    ("RENAME", "seen"): "Substitueix els trens de la volta anterior pels d'ara.",
    ("FT.SEARCH", "search"): "Cerca d'estacions pel nom, encara que estigui mal escrit.",
    ("FT.AGGREGATE", "search"): "Estacions a prop d'un punt, ordenades per distància.",
    ("HSET", "search"): "Desa la fitxa d'una estació (la indexa Redis Search).",
    ("ZINCRBY", "searches"): "Suma un punt a l'estació al rànquing de les més buscades.",
    ("ZADD", "searches"): "Desa el trajecte a les cerques recents de l'usuari.",
    ("GET", "cache"): "Mira si la resposta ja és a la memòria cau.",
    ("SET", "cache"): "Desa la resposta a la memòria cau, amb caducitat.",
    ("ZADD", "reminders:due"): "Programa un avís: la puntuació és l'hora en què s'ha d'enviar.",
    ("ZRANGEBYSCORE", "reminders:due"): "El worker mira quins avisos ja toca enviar.",
    ("ZREM", "reminders:due"): "Treu l'avís de la cua: ja s'ha enviat.",
    ("LPUSH", "avisos"): "Desa l'avís a la bústia de l'usuari.",
    ("LTRIM", "avisos"): "Només guarda els últims avisos.",
    ("LRANGE", "avisos"): "Llegeix els últims avisos de l'usuari.",
    ("SET", "marks"): "Posa una marca que caduca sola.",
    ("INCR", "marks"): "Compta els bitllets escanejats aquesta hora.",
}

_GENERIC = {
    "GET": "Llegeix un valor.", "SET": "Desa un valor.", "DEL": "Esborra la clau.",
    "EXPIRE": "Posa caducitat: Redis l'esborrarà sol d'aquí a {n} s.",
    "HSET": "Desa camps d'un Hash.", "HGETALL": "Llegeix tot un Hash.", "HMGET": "Llegeix camps d'un Hash.",
    "HGET": "Llegeix un camp d'un Hash.", "HINCRBY": "Suma a un camp d'un Hash, de manera atòmica.",
    "ZADD": "Afegeix o actualitza membres d'un Sorted Set.", "ZREM": "Treu un membre d'un Sorted Set.",
    "ZRANGE": "Llegeix un tros d'un Sorted Set, ja ordenat.", "ZCARD": "Quants membres té el Sorted Set.",
    "ZINCRBY": "Suma punts a un membre; l'ordre s'actualitza sol.",
    "SADD": "Afegeix a un Set.", "SISMEMBER": "Mira si és dins del Set.", "SMEMBERS": "Llegeix tot el Set.",
    "INCR": "Suma 1 a un comptador, de manera atòmica.",
    "INCRBY": "Suma a un comptador, de manera atòmica.",
    "XADD": "Afegeix un missatge al final del Stream.", "XRANGE": "Llegeix missatges del Stream.",
    "PUBLISH": "Envia un missatge a tothom que escolta el canal.", "SUBSCRIBE": "Comença a escoltar un canal.",
    "TS.ADD": "Afegeix una mostra a una Time Series.", "TS.RANGE": "Llegeix un interval d'una Time Series.",
    "FT.SEARCH": "Cerca de text dins de Redis.", "EXISTS": "Mira si la clau existeix.",
    "LPUSH": "Afegeix al principi d'una List.", "LRANGE": "Llegeix un tros d'una List.",
    "LTRIM": "Retalla una List.", "RENAME": "Canvia el nom d'una clau.",
}


@dataclass(frozen=True)
class RedisEvent:
    t: float               # hora (segons Unix, amb microsegons)
    client: str            # api, ingest, history, reputation, redisinsight, altres
    command: str           # ZADD
    key: str | None        # rep:ranking
    args: str              # la resta, retallada
    family: str | None     # la rajola que s'encén
    kind: str              # tipus d'estructura
    bloc: int | None
    text: str              # explicació en català
    write: bool
    quiet: bool            # esperes periòdiques dels workers (la pantalla les amaga per defecte)


def _key_of(command: str, args: list[str]) -> str | None:
    if command == "XREADGROUP" and "STREAMS" in (a.upper() for a in args):
        upper = [a.upper() for a in args]
        i = upper.index("STREAMS")
        return args[i + 1] if i + 1 < len(args) else None
    if command in ("XGROUP", "XINFO") and len(args) > 1:
        return args[1]
    if command == "TS.MRANGE":
        return None
    return args[0] if args else None


def _family_of(command: str, key: str | None) -> Family | None:
    if command == "PUBLISH" or command in _LISTEN:
        return _PUBSUB
    if command == "TS.MRANGE":
        return _SERIES
    if key is None:
        return None
    return next((family for pattern, family in _FAMILIES if pattern.search(key)), None)


def classify(when: float, client: str, argv: list[str]) -> RedisEvent | None:
    """Converteix una ordre en un esdeveniment per a la pantalla, o None si no s'ha d'ensenyar."""
    command = argv[0].upper()
    if command in _HIDDEN:
        return None
    args = argv[1:]
    key = _key_of(command, args)
    if key and key.startswith("capo:"):
        return None  # la comparació de "Per què Redis" no s'ensenya: taparia tota la resta
    family = _family_of(command, key)

    text = (
        _TEXTS.get((command, family.id if family else None))
        or _TEXTS.get((command, None))
        or _GENERIC.get(command)
        or (f"{command} sobre {key}." if key else f"{command}.")
    )
    number = next((a for a in args[1:] if a.lstrip("-").isdigit()), "")
    text = text.format(who=SERVICES.get(client, "Un client"), key=key or "", n=number)

    quiet = (
        (command == "XREADGROUP")
        or (command in ("ZRANGE", "ZRANGEBYSCORE") and family is not None
            and family.id in ("rep:pending", "reminders:due"))
        or (family is not None and family.id == "heartbeat")
    )
    shown = args[1:] if args and key == args[0] else args
    rest = " ".join(a if len(a) <= 40 else a[:37] + "…" for a in shown)
    return RedisEvent(
        t=when,
        client=client,
        command=command,
        key=key,
        args=rest[:140],
        family=family.id if family else None,
        kind=family.kind if family else "other",
        bloc=family.bloc if family else None,
        text=text,
        write=command in _WRITES,
        quiet=quiet,
    )


def event_dict(event: RedisEvent) -> dict:
    return asdict(event)


# --- Xifres de cada estructura --------------------------------------------------------

async def _count_keys(r: Redis, pattern: str, limit: int = 2000) -> tuple[int, str | None]:
    """Quantes claus hi ha amb aquest patró (fins a `limit`) i una d'exemple."""
    count, example = 0, None
    async for key in r.scan_iter(match=pattern, count=500):
        count += 1
        example = example or key
        if count >= limit:
            break
    return count, example


async def overview(r: Redis, usernames) -> dict:
    """El que es veu a les rajoles: mides, cues pendents, caducitats, memòria...

    `usernames(ids)` retorna {id: nom} (de PostgreSQL) per al top del rànquing.
    """
    info = await r.info()
    streams = []
    for key in ("stream:feed", "stream:reports"):
        length = await r.xlen(key)
        try:
            groups = await r.xinfo_groups(key)
        except Exception:  # el stream encara no existeix
            groups = []
        streams.append({
            "key": key,
            "length": length,
            "groups": [
                {"name": g["name"], "consumers": g["consumers"], "pending": g["pending"], "lag": g.get("lag")}
                for g in groups
            ],
        })

    top = await r.zrevrange("rep:ranking", 0, 2, withscores=True)
    names = await usernames([int(m) for m, _ in top]) if top else {}
    pending_first = await r.zrange("rep:pending", 0, 0, withscores=True)

    trains, train_example = await _count_keys(r, "train:*")
    incidents, _ = await _count_keys(r, "incident:*")
    trip_reports, _ = await _count_keys(r, "trip:*:reports")
    riders, _ = await _count_keys(r, "trip:*:riders")
    ratelimits, _ = await _count_keys(r, "ratelimit:*")

    try:
        series_keys = await r.ts().queryindex(["kind=delay"])
    except Exception:
        series_keys = []
    samples = 0
    for key in series_keys[:60]:
        try:
            samples += int((await r.ts().info(key)).total_samples)
        except Exception:
            continue

    channels = await r.pubsub_channels("trip:*")
    all_channels = list(channels) + list(await r.pubsub_channels("user:*:avisos")) + ["trains:all"]
    numsub = await r.pubsub_numsub(*all_channels) if all_channels else []

    # Blocs 1 i 2: horari, cerques, memòria cau, cartera i avisos
    stations, _ = await _count_keys(r, "station:*", limit=5000)
    cached_trips, _ = await _count_keys(r, "cache:trips:*")
    recent_searches, _ = await _count_keys(r, "user:*:searches")
    inboxes, _ = await _count_keys(r, "avisos:*")
    marks = 0
    for pattern in ("user:*:counted:*", "user:*:habituals:*", "user:*:scans"):
        marks += (await _count_keys(r, pattern))[0]
    reminder_first = await r.zrange("reminders:due", 0, 0, withscores=True)

    return {
        "redis": {
            "version": info.get("redis_version"),
            "keys": await r.dbsize(),
            "memory": info.get("used_memory_human"),
            "ops_per_sec": info.get("instantaneous_ops_per_sec"),
            "clients": info.get("connected_clients"),
        },
        "streams": streams,
        "ranking": {
            "total": await r.zcard("rep:ranking"),
            "top": [{"username": names.get(int(m), f"#{m}"), "reputation": round(s, 2)} for m, s in top],
        },
        "pending": {
            "total": await r.zcard("rep:pending"),
            "next_in_s": max(0, round(pending_first[0][1] / 1000 - time.time())) if pending_first else None,
        },
        "trains": {
            "live": trains,
            "geo": await r.zcard("trains:geo"),
            "example": train_example,
            "example_ttl": await r.ttl(train_example) if train_example else None,
        },
        "reports": {"incidents": incidents, "trip_lists": trip_reports, "riders": riders, "ratelimits": ratelimits},
        "series": {"count": len(series_keys), "samples": samples},
        "pubsub": {"channels": len(channels), "listeners": sum(n for _, n in numsub)},
        "seen": {"trains": await r.scard("trains:seen"), "alerts": await r.scard("alerts:seen")},
        "heartbeat": {"ttl": max(await r.ttl("ingest:heartbeat"), 0) or None},
        "trips": {
            "stations": stations,
            "popular": await r.zcard("stations:popular"),
            "recent_searches": recent_searches,
            "cached": cached_trips,
            "version": ((await r.get("horari:versio")) or "")[:12] or None,
            "reminders": await r.zcard("reminders:due"),
            "reminders_next_in_s": (
                round(reminder_first[0][1] / 1000 - time.time()) if reminder_first else None
            ),
            "inboxes": inboxes,
            "marks": marks,
        },
    }


# --- Per què Redis: la mateixa pregunta a Redis i a PostgreSQL --------------------------
#
# Es crea un rànquing de prova amb N usuaris inventats, igual a tots dos llocs:
#   - Redis: un Sorted Set (capo:bench).
#   - PostgreSQL: una taula amb un índex a la puntuació (capo_bench).
# I es fan les dues preguntes del rànquing de l'app, 200 vegades cadascuna:
#   - "Els 10 primers"         ZREVRANGE ... 0 9   vs  ORDER BY score DESC LIMIT 10
#   - "En quina posició estic" ZREVRANK            vs  count(*) dels que tenen més puntuació
# Amb un índex, PostgreSQL també respon de pressa el top 10. La posició és diferent: PostgreSQL
# ha de comptar tots els que hi ha per davant; el Sorted Set de Redis la sap directament.

BENCH_KEY = "capo:bench"
BENCH_TABLE = "capo_bench"
BENCH_ROUNDS = 200


async def _median_ms(run, rounds: int = BENCH_ROUNDS) -> float:
    times = []
    for _ in range(rounds):
        start = time.perf_counter()
        await run()
        times.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(times), 3)


async def compare(r: Redis, pool, size: int) -> dict:
    """Omple el rànquing de prova, mesura les dues preguntes i ho esborra tot."""
    rng = random.Random(42)
    scores = [(i, round(rng.random(), 6)) for i in range(1, size + 1)]
    probe = size // 2  # un usuari del mig: n'hi ha la meitat per davant

    await r.delete(BENCH_KEY)
    # De 1.000 en 1.000: cada ordre ha de cabre en una línia de MONITOR (màxim 64 KB)
    async with r.pipeline(transaction=False) as pipe:
        for start in range(0, size, 1_000):
            pipe.zadd(BENCH_KEY, {str(i): s for i, s in scores[start:start + 1_000]})
        await pipe.execute()

    try:
        async with pool.connection(timeout=10) as conn:
            await conn.execute(f"DROP TABLE IF EXISTS {BENCH_TABLE}")
            await conn.execute(f"CREATE UNLOGGED TABLE {BENCH_TABLE} (user_id int PRIMARY KEY, score float8 NOT NULL)")
            async with conn.cursor() as cur:
                async with cur.copy(f"COPY {BENCH_TABLE} (user_id, score) FROM STDIN") as copy:
                    for row in scores:
                        await copy.write_row(row)
            await conn.execute(f"CREATE INDEX ON {BENCH_TABLE} (score DESC)")
            await conn.execute(f"ANALYZE {BENCH_TABLE}")

            async def pg_top() -> None:
                await (await conn.execute(f"SELECT user_id, score FROM {BENCH_TABLE} ORDER BY score DESC LIMIT 10")).fetchall()

            async def pg_rank() -> None:
                await (await conn.execute(
                    f"SELECT count(*) + 1 FROM {BENCH_TABLE} WHERE score > (SELECT score FROM {BENCH_TABLE} WHERE user_id = %s)",
                    (probe,),
                )).fetchone()

            async def redis_top() -> None:
                await r.zrevrange(BENCH_KEY, 0, 9, withscores=True)

            async def redis_rank() -> None:
                await r.zrevrank(BENCH_KEY, str(probe))

            result = {
                "size": size,
                "rounds": BENCH_ROUNDS,
                "queries": [
                    {"question": "Els 10 primers del rànquing",
                     "redis": {"command": "ZREVRANGE capo:bench 0 9", "ms": await _median_ms(redis_top)},
                     "postgres": {"command": "SELECT … ORDER BY score DESC LIMIT 10", "ms": await _median_ms(pg_top)}},
                    {"question": "En quina posició està un usuari",
                     "redis": {"command": f"ZREVRANK capo:bench {probe}", "ms": await _median_ms(redis_rank)},
                     "postgres": {"command": "SELECT count(*) + 1 … WHERE score > …", "ms": await _median_ms(pg_rank)}},
                ],
            }
            await conn.execute(f"DROP TABLE IF EXISTS {BENCH_TABLE}")
    finally:
        await r.delete(BENCH_KEY)
    return result
