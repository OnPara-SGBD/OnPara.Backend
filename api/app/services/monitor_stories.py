"""Bloc 4 · "Sota el capó": de les ordres de Redis a "què ha passat a l'app".

Cada acció a l'app fa unes quantes ordres seguides a Redis (un report en fa 7 o 8). Per a
algú que no coneix Redis, la llista d'ordres sola no s'entén. Aquí s'agrupen les ordres que
envia un mateix servei gairebé alhora (amb menys de 150 ms entre elles, i acabant en un
PUBLISH si n'hi ha) i se'n fa una "història":

    jordi avisa que el R11 de les 09:05 va 8 min tard
      1. Compta quants reports ha fet aquesta persona en 10 minuts, per evitar el spam.
      2. Guarda el report perquè tothom el vegi. S'esborrarà sol d'aquí a 6 hores.
      ...

Els passos s'expliquen sense paraules tècniques; les ordres de veritat s'envien igualment
perquè la pantalla les pugui ensenyar a qui les vulgui veure.
"""

import json
import re
from dataclasses import dataclass, field

from app.services.monitor import RedisEvent

GAP_S = 0.15          # ordres més separades que això ja són una altra acció
MAX_ITEMS = 60        # una "història" no pot créixer per sempre (per exemple, durant el seed)


@dataclass
class Item:
    event: RedisEvent
    argv: list[str]


@dataclass
class StoryBuilder:
    """Va agrupant les ordres de cada servei i retorna les accions que ja han acabat."""

    _open: dict[str, list[Item]] = field(default_factory=dict)
    _closed: list[list[Item]] = field(default_factory=list)

    def add(self, event: RedisEvent, argv: list[str]) -> None:
        items = self._open.get(event.client)
        if items and (event.t - items[-1].event.t > GAP_S or len(items) >= MAX_ITEMS):
            self._closed.append(items)
            items = None
        if items is None:
            items = self._open[event.client] = []
        items.append(Item(event, argv))
        if event.command == "PUBLISH":
            # Avisar els mòbils és l'últim pas de cada acció (report, vot, comprovació). El que
            # ve després és una altra cosa: normalment, els mòbils que tornen a carregar la pantalla.
            self._closed.append(items)
            del self._open[event.client]

    def take_ready(self, now: float) -> list[list[Item]]:
        ready, self._closed = self._closed, []
        for client, items in list(self._open.items()):
            if now - items[-1].event.t > GAP_S:
                ready.append(items)
                del self._open[client]
        return sorted(ready, key=lambda items: items[0].event.t)


# --- Coses que cal buscar per explicar-ho bé ------------------------------------------

class Lookup:
    """Noms per a les històries: "R11 de les 09:05" en lloc de demo-R11-0905, "jordi" en lloc de 46.

    Les funcions les passa el WebSocket (llegeixen PostgreSQL i Redis) i aquí es guarden en memòria.
    """

    def __init__(self, trips, usernames, report_author) -> None:
        self._trips, self._usernames, self._report_author = trips, usernames, report_author
        self._trip_cache: dict[str, str] = {}
        self._user_cache: dict[int, str] = {}
        self._author_cache: dict[str, str] = {}
        self.last_publish: dict[str, float] = {}  # tren -> hora de l'últim avís als mòbils

    async def trip(self, trip_id: str | None) -> str:
        if not trip_id:
            return "un tren"
        if trip_id not in self._trip_cache:
            info = (await self._trips([trip_id])).get(trip_id)
            self._trip_cache[trip_id] = f"{info.route} de les {info.departure}" if info else trip_id
        return self._trip_cache[trip_id]

    async def user(self, user_id: str | None) -> str:
        if not user_id or not user_id.isdigit():
            return "algú"
        uid = int(user_id)
        if uid not in self._user_cache:
            self._user_cache[uid] = (await self._usernames([uid])).get(uid, "algú")
        return self._user_cache[uid]

    async def author(self, report_id: str) -> str:
        if report_id not in self._author_cache:
            self._author_cache[report_id] = await self._report_author(report_id) or "algú"
        return self._author_cache[report_id]


# --- Cada ordre, en paraules normals ---------------------------------------------------

def _human_seconds(value: str) -> str:
    try:
        seconds = int(value)
    except ValueError:
        return f"{value} s"
    for unit, size in (("dies", 86400), ("hores", 3600), ("minuts", 60)):
        if seconds >= size and seconds % size == 0:
            n = seconds // size
            return f"{n} {unit}" if n != 1 else {"dies": "1 dia", "hores": "1 hora", "minuts": "1 minut"}[unit]
    return f"{seconds} segons"


def _plain(item: Item) -> str:
    e, argv = item.event, item.argv
    cmd, fam, who = e.command, e.family, e.client
    args = argv[1:]

    if fam == "ratelimit":
        return "Compta quants reports ha fet aquesta persona en 10 minuts, per evitar el spam."
    if fam == "incident":
        if cmd == "HSET" and "category" in args[1:]:
            return "Guarda el report en una fitxa perquè tothom el pugui veure."
        if cmd == "HSET" and "status" in args[1:]:
            status = args[args.index("status") + 1] if args.index("status") + 1 < len(args) else ""
            return {
                "fiable": "Marca el report com a fiable a la fitxa.",
                "descartat": "Marca el report com a descartat a la fitxa.",
                "eliminat": "Marca el report com a eliminat: deixa de sortir a l'app.",
            }.get(status, "Canvia l'estat del report.")
        if cmd == "HINCRBY" and len(args) >= 3:
            positive = args[2] != "-1"
            return {
                ("confirmations", True): "Suma un vot a favor al comptador del report.",
                ("confirmations", False): "Resta el vot a favor que havia fet abans.",
                ("denials", True): "Suma un vot en contra al comptador del report.",
                ("denials", False): "Resta el vot en contra que havia fet abans.",
            }.get((args[1], positive), "Canvia els vots del report.")
        return "Llegeix la fitxa del report (categoria, vots i estat)."
    if fam == "trip-reports":
        if cmd == "ZADD":
            return "L'afegeix a la llista de reports del tren, que ja està ordenada per hora."
        return "Agafa els reports més nous del tren (la llista ja està ordenada per hora)."
    if fam == "stream:reports":
        if cmd == "XADD":
            return "Deixa el report a la cua: un procés en segon pla el comprovarà després, sense fer esperar el mòbil."
        if cmd == "XREADGROUP":
            return "El procés de reputació mira si a la cua hi ha reports nous."
        if cmd == "XACK":
            return "Marca a la cua que aquest report ja està apuntat, perquè no es perdi ni es repeteixi."
    if fam == "stream:feed":
        if cmd == "XADD":
            return "Deixa la dada de Renfe a la cua perquè els processos en segon pla la facin servir."
        if cmd == "XREADGROUP":
            return "Un procés en segon pla mira si hi ha dades noves de Renfe a la cua."
        if cmd == "XACK":
            return "Marca a la cua que aquesta dada ja està feta."
    if fam == "pubsub":
        return "Avisa a l'instant tots els mòbils que tenen aquest tren obert, sense que hagin de tornar a preguntar."
    if fam == "rep:pending":
        if cmd == "ZADD":
            return "L'apunta a la llista de pendents, amb l'hora en què toca comprovar-lo."
        if cmd == "ZREM":
            return "El treu de la llista de pendents: ja està decidit."
        return "Mira a la llista de pendents si ja toca comprovar algun report."
    if fam == "rep:ranking":
        if cmd == "ZADD" and len(args) >= 3:
            return f"Desa la nova reputació ({args[-2].replace('.', ',')[:4]}) al rànquing, que es reordena sol."
        if cmd == "ZMSCORE":
            return "Mira la reputació de les persones que hi han votat: com més fiables, més pesa el seu vot."
        if cmd == "ZREVRANK":
            return "Troba en quina posició del rànquing està, sense haver d'ordenar ningú."
        if cmd == "ZSCORE":
            return "Llegeix la seva reputació."
        if cmd == "ZCARD":
            return "Compta quanta gent hi ha al rànquing."
        if cmd in ("ZREVRANGE", "ZRANGE"):
            return "Agafa els primers del rànquing: ja estan ordenats."
        if cmd == "ZREM":
            return "El treu del rànquing."
    if fam == "train":
        if who == "reputation":
            return "Mira si Renfe ha cancel·lat el tren."
        if cmd in ("HSET", "HMSET"):
            return "Guarda com va el tren ara mateix (retard, propera parada)."
        return "Llegeix com va el tren ara mateix: retard i propera parada, d'una sola vegada."
    if fam == "riders":
        if cmd == "SADD":
            return "L'apunta a la llista de gent que va en aquest tren (si ja hi era, no es repeteix)."
        if cmd == "SCARD":
            return "Compta quanta gent va en aquest tren."
        return "Mira si aquesta persona ha dit que va en aquest tren."
    if fam == "trains:geo":
        return "Guarda on és el tren al mapa." if cmd == "GEOADD" else "Busca quins trens hi ha a prop."
    if fam == "ts":
        if cmd == "TS.ADD":
            return "Apunta el retard d'ara a l'historial del tren."
        if cmd == "TS.MRANGE":
            return "Llegeix l'historial de retards de tots els trens alhora; Redis ja els suma per hores."
        if who == "reputation":
            return "Mira quin retard deia Renfe en aquell moment, per comparar-lo amb el report."
        return "Llegeix l'historial de retards dels últims dies; Redis ja el resumeix per hores."
    if fam == "heartbeat":
        return "Deixa una marca que diu «estic funcionant» (s'esborra sola si deixa de fer-ho)."
    if fam == "search":
        return "Busca estacions pel nom, encara que no s'escriguin exactament igual."
    if cmd in ("SUBSCRIBE", "PSUBSCRIBE"):
        return "Es queda escoltant els avisos d'aquest tren."
    if cmd in ("UNSUBSCRIBE", "PUNSUBSCRIBE"):
        return "Deixa d'escoltar els avisos d'aquest tren."
    return e.text


def _command_line(item: Item) -> str:
    parts = [item.argv[0].upper()] + [a if len(a) <= 40 else a[:37] + "…" for a in item.argv[1:]]
    line = " ".join(parts)
    return line if len(line) <= 160 else line[:157] + "…"


def _steps(items: list[Item]) -> list[dict]:
    steps: list[dict] = []
    for item in items:
        e = item.event
        if e.command in ("EXPIRE", "PEXPIRE") and steps and steps[-1]["key"] == e.key and len(item.argv) > 2:
            # La caducitat va amb el pas anterior: "Guarda... S'esborrarà sol d'aquí a 6 hores."
            steps[-1]["text"] += f" S'esborrarà sol d'aquí a {_human_seconds(item.argv[2])}."
            steps[-1]["commands"].append(_command_line(item))
            continue
        text = _plain(item)
        if steps and steps[-1]["text"] == text:
            steps[-1]["count"] += 1
            steps[-1]["commands"].append(_command_line(item))
            continue
        steps.append({"text": text, "kind": e.kind, "family": e.family, "key": e.key, "count": 1,
                      "commands": [_command_line(item)]})
    return steps


# --- El títol: què ha passat ------------------------------------------------------------

_CATEGORY = {
    "puntual": "va a l'hora",
    "retard": "va tard",
    "ple": "va ple",
    "aturat": "està aturat",
    "sense_clima": "no té climatització",
    "incidencia": "té una incidència",
    "cancellat": "està cancel·lat",
}

_WHO = {
    "api": "L'app",
    "reputation": "Worker de reputació",
    "history": "Worker d'històric",
    "ingest": "Recol·lector de Renfe",
    "notifier": "Worker d'avisos",
    "live": "Worker en directe",
    "redisinsight": "RedisInsight",
}

_TRIP_IN_KEY = re.compile(r"^(?:train:|ts:delay:|trip:)([^:]+)")


def _pairs(args: list[str]) -> dict[str, str]:
    return {args[i]: args[i + 1] for i in range(0, len(args) - 1, 2)}


def _trip_of(items: list[Item]) -> str | None:
    for item in items:
        key = item.event.key or ""
        match = _TRIP_IN_KEY.match(key)
        if match and key != "trains:geo":
            return match.group(1)
    return None


async def describe(items: list[Item], lookup: Lookup) -> dict:
    """Una "història" per a la pantalla: icona, títol, passos i les ordres de veritat."""
    first, last = items[0].event, items[-1].event
    client = first.client

    def by(command: str, family: str | None = None) -> list[Item]:
        return [i for i in items if i.event.command == command and (family is None or i.event.family == family)]

    trip_id = _trip_of(items)
    icon, title = "other", None
    periodic = False  # el worker torna a mirar sense canviar res: s'amaga per defecte

    if client == "api" and by("XADD", "stream:reports"):
        fields = _pairs(by("HSET", "incident")[0].argv[2:]) if by("HSET", "incident") else {}
        alias = fields.get("alias", "Algú")
        phrase = _CATEGORY.get(fields.get("category", ""), "té alguna cosa a dir")
        if fields.get("category") == "retard" and fields.get("observed_delay_min"):
            phrase = f"va {fields['observed_delay_min']} min tard"
        icon, title = "report", f"{alias} avisa que el {await lookup.trip(fields.get('trip_id') or trip_id)} {phrase}"
    elif by("HINCRBY", "incident"):
        votes = by("HINCRBY", "incident")
        report_id = (votes[0].event.key or "").split(":")[-1]
        author = await lookup.author(report_id)
        up = [v.argv[2] for v in votes if len(v.argv) > 3 and v.argv[3] != "-1"]
        icon = "vote"
        if "confirmations" in up and "denials" not in up:
            title = f"Algú confirma el report de {author}"
        elif "denials" in up:
            title = f"Algú diu que el report de {author} no és cert"
        else:
            title = f"Algú treu el seu vot del report de {author}"
    elif any(i.argv[2:4] == ["status", "eliminat"] for i in by("HSET", "incident")):
        report_id = (by("HSET", "incident")[0].event.key or "").split(":")[-1]
        icon, title = "moderation", f"Un administrador elimina el report de {await lookup.author(report_id)}"
    elif client == "reputation" and by("ZADD", "rep:ranking"):
        zadd = by("ZADD", "rep:ranking")[0].argv
        user = await lookup.user(zadd[-1])
        status = next((i.argv[3] for i in by("HSET", "incident") if i.argv[2:3] == ["status"] and len(i.argv) > 3), None)
        if status is None:
            for i in by("PUBLISH"):
                try:
                    status = json.loads(i.argv[2]).get("status")
                except (ValueError, IndexError, AttributeError):
                    continue
        verdict = {"fiable": "era cert ✓", "descartat": "no era cert ✗"}.get(status or "", "ja està comprovat")
        icon, title = "check", f"Comprovació automàtica: el report de {user} {verdict}"
    elif client == "api" and by("ZREM", "rep:ranking"):
        icon, title = "moderation", "Un administrador bloqueja un usuari: surt del rànquing"
    elif client == "reputation" and any("XX" not in [a.upper() for a in i.argv] for i in by("ZADD", "rep:pending")):
        icon, title = "pending", "Un report nou queda pendent de comprovar"
    elif client == "reputation" and by("ZADD", "rep:pending"):
        icon, title = "wait", "El worker de reputació encara no pot decidir un report: hi tornarà d'aquí a una estona"
        periodic = True
    elif by("SADD", "riders"):
        icon, title = "board", f"Algú diu que ha pujat al {await lookup.trip(trip_id)}"
    elif client == "history" and by("TS.ADD"):
        trips = {i.event.key for i in by("TS.ADD")}
        icon = "history"
        title = (f"S'apunta el retard del {await lookup.trip(trip_id)} a l'historial" if len(trips) == 1
                 else f"S'apunten els retards de {len(trips)} trens a l'historial")
    elif by("XADD", "stream:feed"):
        icon, title = "data", "Arriba una dada nova de Renfe"
    elif client == "api" and any(i.event.family in ("train", "trip-reports", "riders") for i in items):
        if trip_id and first.t - lookup.last_publish.get(trip_id, 0) < 1.5:
            # Just després d'un avís per Pub/Sub: són els mòbils que es posen al dia sols
            icon, title = "connect", f"Els mòbils que tenen obert el {await lookup.trip(trip_id)} s'actualitzen sols"
        else:
            icon, title = "view", f"Algú obre la pantalla del {await lookup.trip(trip_id)}"
    elif by("ZREVRANGE", "rep:ranking"):
        icon, title = "ranking", "Algú mira el rànquing de viatgers"
    elif by("TS.MRANGE"):
        icon, title = "ranking", "Algú mira quins trens arriben tard més sovint"
    elif by("ZREVRANK", "rep:ranking") or by("ZSCORE", "rep:ranking"):
        icon, title = "profile", "Algú mira el seu perfil i la seva reputació"
    elif client == "api" and by("TS.RANGE"):
        icon, title = "chart", f"Algú mira la puntualitat del {await lookup.trip(trip_id)}"
    elif by("SUBSCRIBE") or by("PSUBSCRIBE"):
        icon, title = "connect", f"Un mòbil es connecta per rebre els avisos del {await lookup.trip(trip_id)} al moment"
    elif by("SET", "heartbeat"):
        icon, title = "wait", "El recol·lector de Renfe avisa que està funcionant"
        periodic = True
    elif all(i.event.quiet for i in items) or client in ("reputation", "history", "notifier", "live"):
        # Un worker que mira si té feina i no fa cap canvi
        icon, title = "wait", f"{_WHO.get(client, client)} mira si té feina pendent"
        periodic = True

    for item in by("PUBLISH"):
        channel = item.event.key or ""
        if channel.startswith("trip:"):
            lookup.last_publish[channel.removeprefix("trip:")] = last.t

    return {
        "id": f"{first.t:.6f}-{client}",
        "t": first.t,
        "icon": icon,
        "who": _WHO.get(client, client),
        "client": client,
        "title": title or f"{_WHO.get(client, client)} fa {len(items)} operacions a Redis",
        "steps": [{k: v for k, v in s.items() if k != "key"} for s in _steps(items)],
        "ms": round((last.t - first.t) * 1000, 2),
        "count": len(items),
        "quiet": periodic or all(i.event.quiet for i in items),
    }
