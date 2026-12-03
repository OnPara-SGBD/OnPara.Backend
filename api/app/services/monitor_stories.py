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

Els serveis que treballen per lots (el recol·lector i els workers que llegeixen stream:feed)
fan centenars d'ordres seguides a cada volta de Renfe, cada 30 s. Tot el lot és una sola
història ("El mapa es posa al dia: 118 trens"), amb els passos sumats: si no, la pantalla
s'ompliria de targetes iguals.
"""

import json
import re
from dataclasses import dataclass, field

from app.services.monitor import RedisEvent

GAP_S = 0.15          # ordres més separades que això ja són una altra acció
MAX_ITEMS = 400       # una "història" no pot créixer per sempre (per exemple, durant el seed)
MAX_ITEMS_BULK = 6000  # un lot de Renfe: ~240 missatges, i cada worker en fa unes quantes ordres per missatge
MAX_COMMANDS = 8      # ordres de veritat que s'envien per pas (la resta només es compten)
REPEAT_S = 75         # una pantalla que es torna a llegir sola (cada 15, 30 o 60 s) no es repeteix

# Serveis que treballen per lots: un PUBLISH no tanca la història (n'hi pot haver un per tren)
BULK = frozenset({"ingest", "live", "notifier", "history", "horari", "habituals"})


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
        bulk = event.client in BULK
        items = self._open.get(event.client)
        if items and (event.t - items[-1].event.t > GAP_S or len(items) >= (MAX_ITEMS_BULK if bulk else MAX_ITEMS)):
            self._closed.append(items)
            items = None
        if items is None:
            items = self._open[event.client] = []
        items.append(Item(event, argv))
        if event.command == "PUBLISH" and not bulk:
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

    def __init__(self, trips, usernames, report_author, stations=None) -> None:
        self._trips, self._usernames, self._report_author = trips, usernames, report_author
        self._stations = stations
        self._trip_cache: dict[str, str] = {}
        self._user_cache: dict[int, str] = {}
        self._author_cache: dict[str, str] = {}
        self._station_cache: dict[str, str] = {}
        self.last_publish: dict[str, float] = {}  # tren -> hora de l'últim avís als mòbils
        self.last_screen: dict[tuple[str, str], float] = {}  # (servei, títol) -> última vegada

    async def station(self, stop_id: str) -> str:
        if stop_id not in self._station_cache:
            name = await self._stations(stop_id) if self._stations else None
            self._station_cache[stop_id] = name or stop_id
        return self._station_cache[stop_id]

    def repeated(self, client: str, title: str, t: float) -> bool:
        """Si la mateixa pantalla s'ha llegit fa poc: és el mòbil que es posa al dia sol."""
        if len(self.last_screen) > 500:
            self.last_screen.clear()
        last = self.last_screen.get((client, title))
        self.last_screen[(client, title)] = t
        return last is not None and t - last < REPEAT_S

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
        channel = e.key or ""
        if cmd in ("SUBSCRIBE", "PSUBSCRIBE"):
            if channel == "trains:all":
                return "Es queda escoltant els canvis de tots els trens, per moure'ls al mapa."
            if channel.endswith(":avisos"):
                return "Es queda escoltant els avisos d'aquesta persona."
            return "Es queda escoltant els avisos d'aquest tren."
        if cmd in ("UNSUBSCRIBE", "PUNSUBSCRIBE"):
            return "Deixa d'escoltar el canal: el mòbil ha tancat la pantalla."
        if channel == "trains:all":
            return "Avisa a l'instant tots els mòbils que tenen el mapa obert."
        if channel.endswith(":avisos"):
            return "Envia l'avís a l'instant al mòbil de la persona, si té l'app oberta."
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
        if who == "live":
            return "Llegeix com anava el tren, per saber què ha canviat."
        return "Llegeix com va el tren ara mateix: retard i propera parada, d'una sola vegada."
    if fam == "riders":
        if cmd == "SADD":
            return "L'apunta a la llista de gent que va en aquest tren (si ja hi era, no es repeteix)."
        if cmd == "SCARD":
            return "Compta quanta gent va en aquest tren."
        return "Mira si aquesta persona ha dit que va en aquest tren."
    if fam == "trains:geo":
        if cmd == "GEOADD":
            return "Guarda on és el tren al mapa."
        if cmd == "ZREM":
            return "Treu del mapa els trens que ja han acabat."
        if cmd in ("ZRANGE", "ZCARD"):
            return "Agafa la llista dels trens que hi ha al mapa."
        return "Busca quins trens hi ha a prop."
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
        if cmd in ("HSET", "HMSET"):
            return "Guarda la fitxa de l'estació: Redis Search la indexa sola."
        if cmd in ("HGET", "HMGET", "HGETALL"):
            return "Llegeix el nom de l'estació."
        if cmd == "FT.AGGREGATE":
            return "Busca les estacions més properes, ordenades per distància."
        if cmd == "FT.INFO":
            return "Comprova que l'índex de cerca d'estacions existeix."
        if cmd in ("FT.CREATE", "FT.DROPINDEX"):
            return "Prepara l'índex de cerca d'estacions."
        return "Busca estacions pel nom, encara que no s'escriguin exactament igual."
    if fam == "seen":
        if (e.key or "").startswith("alerts:"):
            return "Mira si l'avís de Renfe és nou: un Set no el repeteix, així s'envia un sol cop."
        if cmd == "SDIFF" or cmd == "SDIFFSTORE":
            return "Compara amb la volta anterior: els trens que ja no hi són han acabat."
        if cmd == "RENAME":
            return "Substitueix la llista de la volta anterior per la d'ara."
        if cmd in ("DEL", "UNLINK"):
            return "Prepara una llista buida per als trens d'aquesta volta."
        if cmd == "SADD":
            return "Apunta quins trens hi ha ara, per saber després quins han desaparegut."
        return "Llegeix quins trens hi havia a la volta anterior."
    if fam == "searches":
        if cmd == "ZINCRBY":
            return "Suma un punt a l'estació al rànquing de les més buscades."
        if cmd == "ZADD":
            return "Apunta el trajecte a les cerques recents de la persona, ordenades per hora."
        if cmd in ("ZREMRANGEBYRANK", "ZREMRANGEBYSCORE"):
            return "Només en guarda les últimes."
        if (e.key or "") == "stations:popular":
            return "Agafa les estacions més buscades: ja estan ordenades."
        return "Llegeix les cerques recents de la persona, ja ordenades."
    if fam == "cache":
        key = e.key or ""
        if key == "horari:versio":
            return "Apunta la versió nova de l'horari." if cmd == "SET" else "Mira quina versió de l'horari de Renfe hi ha."
        what, verb = (("els recorreguts de les línies", "són") if key.startswith("cache:map:")
                      else ("aquesta cerca de trens", "és"))
        if cmd == "SET":
            return f"Guarda {what} a la memòria cau, perquè la propera vegada sigui instantani."
        return f"Mira si {what} ja {verb} a la memòria cau, per no haver de preguntar a PostgreSQL."
    if fam == "reminders:due":
        if cmd == "ZADD":
            return "Programa l'avís: la puntuació és l'hora en què s'ha d'enviar."
        if cmd == "ZREM":
            return "Treu l'avís de la llista de pendents."
        return "Mira si ja toca enviar algun avís de la cartera."
    if fam == "avisos":
        if cmd in ("LPUSH", "RPUSH"):
            return "Desa l'avís a la bústia de la persona, el més nou primer."
        if cmd == "LTRIM":
            return "Només en guarda els últims."
        return "Llegeix els últims avisos de la persona."
    if fam == "marks":
        key = e.key or ""
        if ":counted:" in key:
            return "Comprova que aquesta cerca no s'hagi comptat ja (cada persona compta un cop cada 6 hores)."
        if ":habituals:" in key:
            return "Comprova que avui encara no s'hagin posat els seus trens habituals a la cartera."
        return "Compta quants bitllets ha escanejat aquesta hora (n'hi ha un límit)."
    return e.text


def _command_line(item: Item) -> str:
    parts = [item.argv[0].upper()] + [a if len(a) <= 40 else a[:37] + "…" for a in item.argv[1:]]
    line = " ".join(parts)
    return line if len(line) <= 160 else line[:157] + "…"


def _steps(items: list[Item], aggregate: bool = False) -> list[dict]:
    """Els passos d'una història. Els passos seguits que diuen el mateix es compten un sol cop
    (×3); en un lot (aggregate) se sumen tots els iguals, encara que vagin intercalats."""
    steps: list[dict] = []
    by_text: dict[str, dict] = {}
    previous: dict | None = None     # el pas on ha anat l'ordre anterior
    previous_key: str | None = None

    def add_command(step: dict, item: Item) -> None:
        if len(step["commands"]) < MAX_COMMANDS:
            step["commands"].append(_command_line(item))
        else:
            step["more"] += 1

    for item in items:
        e = item.event
        if e.command in ("EXPIRE", "PEXPIRE") and previous is not None and previous_key == e.key and len(item.argv) > 2:
            # La caducitat va amb el pas anterior: "Guarda... S'esborrarà sol d'aquí a 6 hores."
            suffix = f" S'esborrarà sol d'aquí a {_human_seconds(item.argv[2])}."
            if not previous["suffix"]:
                previous["suffix"] = suffix
            add_command(previous, item)
            continue
        text = _plain(item)
        step = by_text.get(text) if aggregate else (steps[-1] if steps and steps[-1]["base"] == text else None)
        if step is None:
            step = {"base": text, "suffix": "", "kind": e.kind, "family": e.family, "count": 0, "commands": [], "more": 0}
            steps.append(step)
            by_text[text] = step
        step["count"] += 1
        add_command(step, item)
        previous, previous_key = step, e.key

    if aggregate:
        # En un lot: primer llegir de la cua, després la feina i al final confirmar-la (XACK)
        order = {"XREADGROUP": 0, "XACK": 2}
        steps.sort(key=lambda step: order.get(step["commands"][0].split(" ", 1)[0], 1))

    result = []
    for step in steps:
        commands = step["commands"]
        if step["more"]:
            commands = commands + [f"… i {step['more']} ordres més com aquestes"]
        result.append({"text": step["base"] + step["suffix"], "kind": step["kind"], "family": step["family"],
                       "count": step["count"], "commands": commands})
    return result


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
    "horari": "Càrrega de l'horari",
    "notifier": "Worker d'avisos",
    "live": "Worker en directe",
    "reminders": "Worker de recordatoris",
    "habituals": "Job dels habituals",
    "redisinsight": "RedisInsight",
    "altres": "Un altre programa",
}

WORKERS = frozenset(_WHO) - {"api", "redisinsight", "altres"}

# Pantalles que el mòbil torna a carregar soles: si es repeteixen de seguida, s'amaguen
_SCREENS = frozenset({"view", "map", "search", "ranking", "profile", "chart", "inbox"})

_TRIP_IN_KEY = re.compile(r"^(?:train:|ts:delay:|trip:)([^:]+)")


def _pairs(args: list[str]) -> dict[str, str]:
    return {args[i]: args[i + 1] for i in range(0, len(args) - 1, 2)}


def _xadd_fields(argv: list[str]) -> dict[str, str]:
    """Els camps d'un XADD: el que va després de l'id ("*")."""
    start = argv.index("*") + 1 if "*" in argv else 3
    return _pairs(argv[start:])


def _json_field(raw: str, name: str) -> str | None:
    try:
        value = json.loads(raw).get(name)
    except (ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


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
    elif client == "ingest" and by("XADD", "stream:feed"):
        events = [_xadd_fields(i.argv) for i in by("XADD", "stream:feed")]
        updates = [f for f in events if f.get("type") == "trip_update"]
        running = len({f.get("trip_id") for f in updates if f.get("status") != "finalitzat"})
        finished = sum(1 for f in updates if f.get("status") == "finalitzat")
        alerts = sum(1 for f in events if f.get("type") == "alert")
        icon, title = "data", f"Arriben les dades de Renfe: {running} trens en circulació"
        extra = [f"{finished} {'ha' if finished == 1 else 'han'} acabat"] if finished else []
        extra += [f"{alerts} avisos nous" if alerts > 1 else "1 avís nou"] if alerts else []
        if extra:
            title += ", " + " i ".join(extra)
    elif by("XADD", "stream:feed"):
        icon, title = "data", "Arriba una dada nova de Renfe"
    elif client == "live" and by("HSET", "train"):
        trains = {i.event.key for i in by("HSET", "train")}
        icon = "map"
        title = (f"El {await lookup.trip(trip_id)} es mou al mapa" if len(trains) == 1
                 else f"El mapa es posa al dia: {len(trains)} trens amb el retard i la posició d'ara")
    elif client == "notifier" and by("PUBLISH"):
        trips = {i.event.key for i in by("PUBLISH")}
        icon = "bell"
        title = (f"Canvia el retard del {await lookup.trip(trip_id)}: s'avisa al moment qui el segueix"
                 if len(trips) == 1 else
                 f"Canvia el retard de {len(trips)} trens: s'avisa al moment qui els segueix")
    elif client == "horari" and by("HSET", "search"):
        stations = {i.event.key for i in by("HSET", "search")}
        icon, title = "schedule", f"Es carrega l'horari nou de Renfe: {len(stations)} estacions a la cerca"
    elif client == "reminders" and (by("LPUSH", "avisos") or by("PUBLISH")):
        push = (by("LPUSH", "avisos") or by("PUBLISH"))[0]
        user_id = (push.event.key or "").removeprefix("avisos:").removeprefix("user:").removesuffix(":avisos")
        text = _json_field(push.argv[2], "title") if len(push.argv) > 2 else None
        icon = "bell"
        title = f"{await lookup.user(user_id)} rep un avís" + (f": «{text}»" if text else " del seu tren")
    elif client == "habituals" and by("ZADD", "reminders:due"):
        icon = "ticket"
        title = f"El job dels habituals posa a la cartera els trens d'avui ({len(by('ZADD', 'reminders:due'))} avisos programats)"
    elif client == "api" and by("ZADD", "reminders:due"):
        icon, title = "ticket", "Algú guarda un tren a la cartera: es programa l'avís abans de sortir"
    elif client == "api" and by("ZREM", "reminders:due"):
        icon, title = "ticket", "Algú treu un tren de la cartera: s'anul·la l'avís"
    elif client == "api" and any((i.event.key or "").startswith("cache:trips:") for i in by("GET", "cache")):
        key = next(i.event.key for i in by("GET", "cache") if (i.event.key or "").startswith("cache:trips:"))
        parts = key.split(":")  # cache:trips:{versió}:{origen}:{destí}:{dia}
        icon = "search"
        if len(parts) >= 6:
            title = f"Algú busca trens de {await lookup.station(parts[3])} a {await lookup.station(parts[4])}"
        else:
            title = "Algú busca trens per a un trajecte"
        stored = any((i.event.key or "").startswith("cache:trips:") for i in by("SET", "cache"))
        title += (" (primer cop: es pregunta a PostgreSQL i es guarda)" if stored
                  else " (la resposta ja era a la memòria cau)")
    elif client == "api" and by("FT.SEARCH"):
        icon, title = "search", "Algú escriu el nom d'una estació i Redis la troba a cada tecla"
    elif client == "api" and by("FT.AGGREGATE"):
        icon, title = "search", "Algú busca les estacions que té més a prop"
    elif client == "api" and by("INCR", "marks"):
        icon, title = "ticket", "Algú escaneja un bitllet amb la càmera"
    elif client == "api" and by("LRANGE", "avisos"):
        icon, title = "inbox", "Algú mira els seus avisos"
    elif client == "api" and any(i.event.key == "stations:popular" for i in items if i.event.family == "searches"):
        icon, title = "ranking", "Algú mira les estacions més buscades"
    elif client == "api" and any(i.event.family == "searches" for i in items):
        icon, title = "view", "Algú mira els trajectes que ha buscat fa poc"
    elif client == "api" and (by("ZRANGE", "trains:geo") or by("ZCARD", "trains:geo")):
        trains = len(by("HGETALL", "train")) or len(by("HMGET", "train"))
        icon, title = "map", f"Un mòbil carrega el mapa: {trains} trens" if trains else "Un mòbil carrega el mapa"
    elif client == "api" and any((i.event.key or "").startswith("cache:map:") for i in items):
        icon, title = "map", "Un mòbil carrega les línies del mapa (ja eren a la memòria cau)"
        if any((i.event.key or "").startswith("cache:map:") for i in by("SET", "cache")):
            title = "Un mòbil carrega les línies del mapa (primer cop: es calculen i es guarden)"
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
        channel = (by("SUBSCRIBE") or by("PSUBSCRIBE"))[0].event.key or ""
        icon = "connect"
        if channel == "trains:all":
            title = "Un mòbil obre el mapa i es queda escoltant els trens en directe"
        elif channel.endswith(":avisos"):
            title = f"{await lookup.user(channel.split(':')[1])} obre l'app i es queda escoltant els seus avisos"
        else:
            title = f"Un mòbil es connecta per rebre els avisos del {await lookup.trip(trip_id)} al moment"
    elif by("UNSUBSCRIBE") or by("PUNSUBSCRIBE"):
        icon, title = "connect", "Un mòbil tanca una pantalla i deixa d'escoltar"
        periodic = True
    elif by("SET", "heartbeat"):
        icon, title = "wait", "El recol·lector de Renfe avisa que està funcionant"
        periodic = True
    elif all(i.event.quiet for i in items) or client in WORKERS:
        # Un worker que mira si té feina i no fa cap canvi
        icon, title = "wait", f"{_WHO.get(client, client)} mira si té feina pendent"
        periodic = True

    for item in by("PUBLISH"):
        channel = item.event.key or ""
        if channel.startswith("trip:"):
            lookup.last_publish[channel.removeprefix("trip:")] = last.t

    if title and icon in _SCREENS and lookup.repeated(client, title, first.t):
        periodic = True  # la mateixa pantalla un altre cop al cap de pocs segons: s'actualitza sola

    return {
        "id": f"{first.t:.6f}-{client}",
        "t": first.t,
        "icon": icon,
        "who": _WHO.get(client, client),
        "client": client,
        "title": title or f"{_WHO.get(client, client)} fa {len(items)} {'ordre' if len(items) == 1 else 'ordres'} a Redis",
        "steps": _steps(items, aggregate=client in BULK),
        "ms": round((last.t - first.t) * 1000, 2),
        "count": len(items),
        "quiet": periodic or all(i.event.quiet for i in items),
    }
