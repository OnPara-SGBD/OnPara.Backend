"""Dades de prova per desenvolupar sense esperar els altres blocs.

Omple PostgreSQL i Redis amb una línia R11 inventada (Girona - Barcelona-Sants),
uns quants trens, usuaris, trajectes a la cartera, check-ins i reports, amb el
format de db/redis/KEYS.md. Totes les dades porten el prefix "demo-".

    docker compose exec api python scripts/seed_demo.py            # (re)crea les dades
    docker compose exec api python scripts/seed_demo.py --esborrar # només les esborra

Cada vegada que l'executes esborra les dades de prova anteriors i les torna a
crear amb l'hora actual. Els usuaris de prova es conserven (només se'n
esborren les dades): així el seu id no canvia i les sessions obertes a l'app
continuen valent. --esborrar sí que els esborra. L'estat en directe dels trens caduca al cap de 2 hores
(com les dades reals): si desapareix, torna-la a executar.

Usuaris (contrasenya de tots: onpara123): demo, jordi, marta, pau i admin.
"""

import json
import os
import random
import re
import sys
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
import redis
from argon2 import PasswordHasher

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://onpara:onpara@localhost:5432/onpara")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# En desenvolupament, onpara123. Al servidor de la demo (docker-compose.prod.yml), la de
# SEED_PASSWORD de .env.prod: si no, qualsevol podria entrar com a "admin" amb la que és a GitHub.
PASSWORD = os.getenv("SEED_PASSWORD") or "onpara123"
USERS = [("demo", "viatger"), ("jordi", "viatger"), ("marta", "viatger"), ("pau", "viatger"), ("admin", "admin")]

# Historial de reputació (bloc 4): reports antics ja comprovats, cadascun amb el seu
# moviment de punts. "demo" queda com al disseny: 48 reports, 40 encerts, 31 GPS -> 0,82.
HISTORY = {  # usuari: (reports comprovats, encerts, fets amb GPS verificat)
    "demo": (48, 40, 31),
    "jordi": (20, 19, 15),
    "marta": (12, 8, 6),
}
# Històric de retards (bloc 4): 8 setmanes per a cada tren de prova. El 08:05 sol anar
# malament els dilluns i els dijous, per veure-ho a l'estadística "els últims dijous".
HISTORY_WEEKS = 8
LATE_DAYS = {"demo-R11-0805": {0, 3}}  # tren: dies de la setmana que arriba tard 5 de cada 8 setmanes
TS_RETENTION_MS = 90 * 24 * 3600 * 1000
KINDS = [  # (categoria, motiu si era cert, motiu si no ho era)
    ("retard", "Renfe ha confirmat el teu retard", "Renfe no va registrar el retard que vas dir"),
    ("ple", "4 viatgers han confirmat «Ple»", "Ningú ha confirmat «Ple»"),
    ("puntual", "Renfe ha confirmat que anava puntual", "Vas dir puntual i anava +11 min"),
    ("aturat", "3 viatgers han confirmat «Aturat»", "Ningú ha confirmat «Aturat»"),
    ("sense_clima", "2 viatgers han confirmat «Sense clima»", "Ningú ha confirmat «Sense clima»"),
]

# Estacions en ordre Girona -> Barcelona-Sants, amb coordenades aproximades
# i els minuts des de Girona (com al disseny: surt 08:05 i arriba 09:24).
STATIONS = [
    ("demo-girona", "Girona", 41.9794, 2.8170, 0),
    ("demo-caldes", "Caldes de Malavella", 41.8366, 2.8090, 14),
    ("demo-sils", "Sils", 41.8086, 2.7436, 19),
    ("demo-macanet", "Maçanet-Massanes", 41.7714, 2.6721, 26),
    ("demo-granollers", "Granollers Centre", 41.5970, 2.2890, 57),
    ("demo-sants", "Barcelona-Sants", 41.3792, 2.1404, 79),
]
TO_BCN = ["07:35", "08:05", "08:35", "09:05"]  # Girona -> Barcelona-Sants
TO_GIRONA = ["18:05", "18:35"]                 # Barcelona-Sants -> Girona

# Bloc 2: trens Girona -> Barcelona-Sants que surten a prop de l'hora en què s'executa el seed,
# perquè l'Inici, la Cartera i Afegir bitllet mostrin tots els casos sigui l'hora que sigui.
# (identificador, minuts des d'ara que surt, estat en directe, retard en segons, reports dels viatgers)
NOW_TRAINS = [
    ("demo-R11-ara-1", -15, "en_curs", 360, 2),    # ja ha sortit i porta +6 min, amb 2 avisos
    ("demo-R11-ara-2", 40, "programat", 0, 0),     # surt d'aquí a poc, puntual
    ("demo-R11-ara-3", 100, "cancellat", 0, 0),    # cancel·lat
]

# Taules dels trajectes habituals (bloc 2, RF-07), les mateixes que db/postgres/init.sql: una base de
# dades creada abans de RF-07 no les té, i el seed no pot esperar que l'API les hagi creat
HABITUALS_DDL = """
CREATE TABLE IF NOT EXISTS habituals (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id              bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    origin_stop_id       text NOT NULL REFERENCES stations (stop_id),
    destination_stop_id  text NOT NULL REFERENCES stations (stop_id),
    departure            time NOT NULL,
    weekdays             smallint[] NOT NULL CHECK (cardinality(weekdays) BETWEEN 1 AND 7),
    remind_min           smallint NOT NULL DEFAULT 15 CHECK (remind_min BETWEEN 0 AND 120),
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, origin_stop_id, destination_stop_id, departure)
);
CREATE TABLE IF NOT EXISTS habitual_days (
    habitual_id   bigint NOT NULL REFERENCES habituals (id) ON DELETE CASCADE,
    service_date  date NOT NULL,
    PRIMARY KEY (habitual_id, service_date)
);
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS habitual_id bigint REFERENCES habituals (id) ON DELETE SET NULL;
-- Un mateix tren es pot guardar més d'un cop el mateix dia si és amb un altre tram (Girona -> Figueres i
-- Flaçà -> Figueres): no es pot repetir el mateix tren, dia, origen i destinació
ALTER TABLE tickets DROP CONSTRAINT IF EXISTS tickets_user_id_trip_id_service_date_key;
CREATE UNIQUE INDEX IF NOT EXISTS tickets_user_trip_stretch_key
    ON tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id);
"""

LIVE_TTL = 2 * 3600    # train:{trip_id}
REPORT_TTL = 6 * 3600  # trip:{trip_id}:reports, incident:{id}, trip:{trip_id}:riders


def trip_id(hhmm: str) -> str:
    return "demo-R11-" + hhmm.replace(":", "")


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean(pg: psycopg.Connection, r: redis.Redis, keep_users: bool = True) -> None:
    names = [u for u, _ in USERS]
    with pg.cursor() as cur:
        cur.execute("SELECT id FROM reports WHERE trip_id LIKE 'demo-%'")
        report_ids = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT id FROM users WHERE lower(username) = ANY(%s)", (names,))
        user_ids = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT id FROM tickets WHERE user_id = ANY(%s)", (user_ids,))
        ticket_ids = [str(row[0]) for row in cur.fetchall()]
        if keep_users:
            # Les dades dels usuaris de prova, però no els usuaris: el seu id no canvia i els tokens de
            # l'app continuen valent. Es busquen totes les taules que apunten a users (també les que
            # hi afegeixi qualsevol bloc), i com que són ON DELETE CASCADE l'ordre no importa.
            cur.execute(
                """
                SELECT c.conrelid::regclass::text, a.attname
                  FROM pg_constraint c
                  JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
                 WHERE c.contype = 'f' AND c.confrelid = 'users'::regclass
                """
            )
            for table, column in cur.fetchall():
                cur.execute(
                    sql.SQL("DELETE FROM {} WHERE {} = ANY(%s)").format(sql.Identifier(table), sql.Identifier(column)),
                    (user_ids,),
                )
        else:
            # Esborrar els usuaris esborra en cascada els seus trajectes, check-ins, reports i vots
            cur.execute("DELETE FROM users WHERE lower(username) = ANY(%s)", (names,))
        cur.execute("DELETE FROM reports WHERE trip_id LIKE 'demo-%'")
        cur.execute("DELETE FROM stop_delays WHERE trip_id LIKE 'demo-%'")
        cur.execute("DELETE FROM trips WHERE trip_id LIKE 'demo-%'")  # i els seus stop_times
        cur.execute("DELETE FROM routes WHERE route_id LIKE 'demo-%'")
        cur.execute("DELETE FROM stations WHERE stop_id LIKE 'demo-%'")
        cur.execute("DELETE FROM calendar WHERE service_id LIKE 'demo-%'")
        cur.execute("DELETE FROM shapes WHERE shape_id LIKE 'demo-%'")
    pg.commit()

    keys = list(r.scan_iter("train:demo-*")) + list(r.scan_iter("trip:demo-*")) + list(r.scan_iter("ts:delay:demo-*"))
    # Memòria cau de l'horari (bloc 2): els trens de prova canvien sense canviar la versió de l'horari
    keys += list(r.scan_iter("cache:trips:*:demo-*"))
    keys += [f"incident:{rid}" for rid in report_ids]
    if keys:
        r.delete(*keys)
    r.zrem("trains:geo", *[trip_id(t) for t in TO_BCN + TO_GIRONA], *[n[0] for n in NOW_TRAINS])
    if user_ids:
        r.delete(*[f"user:{uid}:searches" for uid in user_ids])  # trajectes consultats (bloc 2)
        r.delete(*[f"avisos:{uid}" for uid in user_ids])         # avisos enviats (bloc 2, RF-07)
    if ticket_ids:
        r.zrem("reminders:due", *ticket_ids)                     # avisos programats (bloc 2, RF-07)
    station_keys = list(r.scan_iter("station:demo-*"))
    if station_keys:
        r.delete(*station_keys)
    if user_ids:
        r.zrem("rep:ranking", *[str(uid) for uid in user_ids])



def add_now_trains(cur: psycopg.Cursor, now: datetime) -> dict[str, datetime]:
    """Crea els trens de NOW_TRAINS (Girona -> Barcelona-Sants) al voltant d'ara. Retorna quan surt cadascun."""
    local = now.astimezone(ZoneInfo("Europe/Madrid"))  # l'horari és en hora d'aquí, no en UTC
    midnight = datetime.combine(local.date(), time(0), local.tzinfo)
    starts = {}
    for tid, minutes, *_ in NOW_TRAINS:
        # Arrodonit al minut i mai abans de les 00:00 (si el seed s'executa just després de mitjanit)
        start = timedelta(minutes=max(int((local - midnight).total_seconds() // 60) + minutes, 0))
        cur.execute("INSERT INTO trips VALUES (%s, 'demo-R11', 'demo-tots', 'Barcelona-Sants', 0, 'demo-R11')", (tid,))
        for seq, (sid, _, _, _, offset) in enumerate(STATIONS, start=1):
            stop = start + timedelta(minutes=offset)  # pot passar de 24:00, com a l'horari de Renfe
            cur.execute("INSERT INTO stop_times VALUES (%s, %s, %s, %s, %s)", (tid, seq, sid, stop, stop))
        starts[tid] = midnight + start
    return starts


def add_now_reports(cur: psycopg.Cursor, user_id: dict[str, int], today: date, now: datetime) -> list[tuple]:
    """Els avisos dels viatgers dels trens de NOW_TRAINS (la Cartera en mostra quants n'hi ha)."""
    texts = [("pau", "retard", 6, "Anem lents des de Caldes"), ("jordi", "ple", None, "No hi ha seients lliures")]
    created_reports = []
    for tid, _, _, _, count in NOW_TRAINS:
        for i, (alias, category, delay, comment) in enumerate(texts[:count]):
            created = now - timedelta(minutes=5 + 4 * i)
            cur.execute(
                "INSERT INTO reports (user_id, trip_id, service_date, category, observed_delay_min, comment, "
                "gps_verified, status, created_at, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, true, 'per_confirmar', %s, %s) RETURNING id",
                (user_id[alias], tid, today, category, delay, comment, created, created + timedelta(hours=6)),
            )
            created_reports.append((cur.fetchone()[0], tid, alias, category, delay, comment, created))
    return created_reports


def add_reputation_history(cur: psycopg.Cursor, user_id: dict[str, int], today: date) -> dict[str, float]:
    """Crea els reports antics de HISTORY amb el seu moviment de reputació. Retorna la reputació de cadascú."""
    rng = random.Random(42)  # sempre les mateixes dades
    madrid = ZoneInfo("Europe/Madrid")
    trips = [trip_id(t) for t in TO_BCN + TO_GIRONA]
    reputation: dict[str, float] = {}
    for username, (total, hits, gps) in HISTORY.items():
        # (dies enrere, tren, tipus, era cert, minuts després de la sortida)
        designed = []
        if username == "demo":  # els 3 últims moviments, com al disseny
            last_tuesday = (today.weekday() - 1) % 7 or 7
            designed = [(0, "demo-R11-0805", 1, True, 10), (0, "demo-R11-0805", 0, True, 20),
                        (last_tuesday, "demo-R11-1835", 2, False, 15)]
        hits_left = hits - sum(1 for d in designed if d[3])
        misses_left = total - hits - sum(1 for d in designed if not d[3])
        outcomes = [True] * hits_left + [False] * misses_left
        rng.shuffle(outcomes)
        items = [(8 + i, rng.choice(trips), rng.randrange(len(KINDS)), ok, 10) for i, ok in enumerate(outcomes)]
        items = sorted(items, key=lambda item: -item[0]) + designed  # del més antic al més nou
        gps_flags = [i < gps for i in range(len(items))]
        rng.shuffle(gps_flags)
        for (days_ago, tid, kind, ok, minutes), gps_ok in zip(items, gps_flags):
            category, reason_ok, reason_ko = KINDS[kind]
            service_date = today - timedelta(days=days_ago)
            hh, mm = int(tid[-4:-2]), int(tid[-2:])
            created = datetime.combine(service_date, time(hh, mm), madrid) + timedelta(minutes=minutes)
            cur.execute(
                "INSERT INTO reports (user_id, trip_id, service_date, category, observed_delay_min, "
                "gps_verified, status, created_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (user_id[username], tid, service_date, category, rng.randint(5, 15) if category == "retard" else None,
                 gps_ok, "fiable" if ok else "descartat", created, created + timedelta(hours=6)),
            )
            cur.execute(
                "INSERT INTO reputation_events (user_id, report_id, delta, reason, created_at) VALUES (%s, %s, %s, %s, %s)",
                (user_id[username], cur.fetchone()[0], 1 if ok else -1, reason_ok if ok else reason_ko,
                 created + timedelta(minutes=30)),
            )
        reputation[username] = round((hits + 1) / (total + 2), 4)  # RF-23
    return reputation



def add_delay_history(cur: psycopg.Cursor, r: redis.Redis, today: date) -> int:
    """Omple ts:delay:{trip_id} (Time Series) i stop_delays amb 8 setmanes de retards inventats."""
    rng = random.Random(7)
    madrid = ZoneInfo("Europe/Madrid")
    ts = r.ts().pipeline(transaction=False)
    rows = []
    total = STATIONS[-1][4]
    for direction, departures, stations in ((0, TO_BCN, STATIONS), (1, TO_GIRONA, STATIONS[::-1])):
        for hhmm in departures:
            tid = trip_id(hhmm)
            bad_days = LATE_DAYS.get(tid, set())
            late_weeks = {wd: set(rng.sample(range(HISTORY_WEEKS), 5)) for wd in bad_days}  # 5 de 8 = 62 %
            hh, mm = map(int, hhmm.split(":"))
            for days_ago in range(7 * HISTORY_WEEKS, 0, -1):
                day = today - timedelta(days=days_ago)
                if day.weekday() in bad_days:
                    late = (days_ago - 1) // 7 in late_weeks[day.weekday()]
                else:
                    late = rng.random() < 0.15
                final_min = rng.randint(6, 15) if late else rng.randint(0, 3)  # retard a l'arribada
                for i, (sid, _, _, _, minutes) in enumerate(stations):
                    offset = minutes if direction == 0 else total - minutes
                    delay_s = round(final_min * 60 * i / (len(stations) - 1))  # creix al llarg del recorregut
                    when = datetime.combine(day, time(hh, mm), madrid) + timedelta(minutes=offset, seconds=delay_s)
                    ts.add(f"ts:delay:{tid}", int(when.timestamp() * 1000), delay_s,
                           retention_msecs=TS_RETENTION_MS, duplicate_policy="last",
                           labels={"kind": "delay", "trip": tid, "route": "R11"})
                    rows.append((tid, day, sid, delay_s, when))
    ts.execute()
    cur.executemany(
        "INSERT INTO stop_delays (trip_id, service_date, stop_id, delay_seconds, recorded_at) VALUES (%s, %s, %s, %s, %s)",
        rows,
    )
    return len(rows)


def seed(pg: psycopg.Connection, r: redis.Redis) -> None:
    now = datetime.now(timezone.utc)
    today = datetime.now(ZoneInfo("Europe/Madrid")).date()
    hasher = PasswordHasher()

    with pg.cursor() as cur:
        # --- Horari (bloc 2) -------------------------------------------------
        cur.executemany(
            "INSERT INTO stations (stop_id, name, lat, lon) VALUES (%s, %s, %s, %s)",
            [(sid, name, lat, lon) for sid, name, lat, lon, _ in STATIONS],
        )
        cur.execute(
            "INSERT INTO routes VALUES ('demo-R11', 'R11', 'Barcelona - Girona - Portbou (demo)', 'C2410C', 'FFFFFF')"
        )
        cur.execute(
            "INSERT INTO calendar VALUES ('demo-tots', true, true, true, true, true, true, true, %s, %s)",
            (today - timedelta(days=60), today + timedelta(days=365)),
        )
        cur.executemany(
            "INSERT INTO shapes VALUES ('demo-R11', %s, %s, %s)",
            [(i, lat, lon) for i, (_, _, lat, lon, _) in enumerate(STATIONS)],
        )
        for direction, departures, stations in ((0, TO_BCN, STATIONS), (1, TO_GIRONA, STATIONS[::-1])):
            for hhmm in departures:
                tid = trip_id(hhmm)
                headsign = stations[-1][1]
                cur.execute(
                    "INSERT INTO trips VALUES (%s, 'demo-R11', 'demo-tots', %s, %s, 'demo-R11')",
                    (tid, headsign, direction),
                )
                h, m = map(int, hhmm.split(":"))
                start = timedelta(hours=h, minutes=m)
                total = STATIONS[-1][4]
                for seq, (sid, _, _, _, minutes) in enumerate(stations, start=1):
                    offset = minutes if direction == 0 else total - minutes
                    t = start + timedelta(minutes=offset)
                    cur.execute("INSERT INTO stop_times VALUES (%s, %s, %s, %s, %s)", (tid, seq, sid, t, t))
        now_starts = add_now_trains(cur, now)

        # --- Usuaris (bloc 4) ------------------------------------------------
        # Si ja existeixen (clean() els conserva), es reaprofiten amb el mateix id
        user_id: dict[str, int] = {}
        for username, role in USERS:
            cur.execute("SELECT id FROM users WHERE lower(username) = %s", (username,))
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    "UPDATE users SET password_hash = %s, role = %s, blocked = false WHERE id = %s",
                    (hasher.hash(PASSWORD), role, existing[0]),
                )
                user_id[username] = existing[0]
            else:
                cur.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (%s, %s, %s) RETURNING id",
                    (username, hasher.hash(PASSWORD), role),
                )
                user_id[username] = cur.fetchone()[0]

        # --- Cartera (bloc 2) ------------------------------------------------
        cur.executemany(
            "INSERT INTO tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id) "
            "VALUES (%s, %s, %s, %s, %s)",
            [
                (user_id["demo"], "demo-R11-0805", today, "demo-girona", "demo-sants"),
                (user_id["demo"], "demo-R11-1835", today, "demo-sants", "demo-girona"),
                (user_id["demo"], "demo-R11-0805", today - timedelta(days=1), "demo-girona", "demo-sants"),
                (user_id["demo"], "demo-R11-1835", today - timedelta(days=2), "demo-sants", "demo-girona"),
            ],
        )
        # Tots els casos de la Cartera (bloc 2): avui (en curs amb retard i avisos, puntual,
        # cancel·lat), propers (un escanejat amb OCR) i un anterior sense retard final conegut
        cur.executemany(
            "INSERT INTO tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id, source) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [(user_id["demo"], tid, today, "demo-girona", "demo-sants", "manual") for tid, *_ in NOW_TRAINS]
            + [
                (user_id["demo"], "demo-R11-0805", today + timedelta(days=1), "demo-girona", "demo-sants", "manual"),
                (user_id["demo"], "demo-R11-1835", today + timedelta(days=3), "demo-sants", "demo-girona", "ocr"),
                (user_id["demo"], "demo-R11-0905", today - timedelta(days=4), "demo-girona", "demo-sants", "manual"),
            ],
        )

        # --- Check-ins i reports (bloc 3) ------------------------------------
        riders = ["jordi", "marta", "pau"]
        cur.executemany(
            "INSERT INTO checkins (user_id, trip_id, service_date, gps_verified) VALUES (%s, 'demo-R11-0805', %s, true)",
            [(user_id[u], today) for u in riders],
        )
        reports = [
            # (alias, categoria, retard observat, comentari, estat, minuts enrere, qui confirma)
            ("jordi", "ple", None, "Ple a partir de Sils", "fiable", 3, ["marta", "pau", "admin", "demo"]),
            ("marta", "aturat", 4, "Aturat 4 min a Caldes", "per_confirmar", 6, ["pau"]),
        ]
        incidents = []
        for alias, category, delay, comment, status, ago, voters in reports:
            created = now - timedelta(minutes=ago)
            cur.execute(
                "INSERT INTO reports (user_id, trip_id, service_date, category, observed_delay_min, comment, "
                "gps_verified, status, created_at, expires_at) "
                "VALUES (%s, 'demo-R11-0805', %s, %s, %s, %s, true, %s, %s, %s) RETURNING id",
                (user_id[alias], today, category, delay, comment, status, created, created + timedelta(hours=6)),
            )
            rid = cur.fetchone()[0]
            cur.executemany(
                "INSERT INTO report_votes (report_id, user_id, vote) VALUES (%s, %s, 1)",
                [(rid, user_id[v]) for v in voters],
            )
            incidents.append((rid, alias, category, delay, comment, status, created, len(voters)))
        now_incidents = add_now_reports(cur, user_id, today, now)

        # --- Trajecte habitual (bloc 2, RF-07) ---------------------------------
        # "De dilluns a divendres, el de les 08:05", lligat als bitllets d'avui i de demà de la cartera
        cur.execute(HABITUALS_DDL)
        cur.execute(
            "INSERT INTO habituals (user_id, origin_stop_id, destination_stop_id, departure, weekdays, remind_min) "
            "VALUES (%s, 'demo-girona', 'demo-sants', '08:05', '{0,1,2,3,4}', 15) RETURNING id",
            (user_id["demo"],),
        )
        habitual_id = cur.fetchone()[0]
        habitual_days = [today, today + timedelta(days=1)]
        cur.execute(
            "UPDATE tickets SET habitual_id = %s WHERE user_id = %s AND trip_id = 'demo-R11-0805' AND service_date = ANY(%s)",
            (habitual_id, user_id["demo"], habitual_days),
        )
        cur.executemany("INSERT INTO habitual_days VALUES (%s, %s)", [(habitual_id, d) for d in habitual_days])
        cur.execute(
            "SELECT trip_id, id FROM tickets WHERE user_id = %s AND trip_id LIKE 'demo-R11-ara-%%'", (user_id["demo"],)
        )
        now_tickets = dict(cur.fetchall())

        # --- Historial de reputació (bloc 4) ---------------------------------
        reputation = add_reputation_history(cur, user_id, today)

        # --- Històric de retards (bloc 4) ------------------------------------
        delay_samples = add_delay_history(cur, r, today)

        # --- Retard final dels trajectes anteriors de la cartera (bloc 2, RF-09) ---
        # Com al disseny: +12 i 0. L'històric d'aquí dalt ja n'ha posat un d'inventat
        # per a aquests dies; el substituïm perquè la Cartera mostri sempre aquests.
        cur.executemany(
            "INSERT INTO stop_delays (trip_id, service_date, stop_id, delay_seconds) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (trip_id, service_date, stop_id) DO UPDATE SET delay_seconds = EXCLUDED.delay_seconds",
            [
                ("demo-R11-0805", today - timedelta(days=1), "demo-sants", 12 * 60),
                ("demo-R11-1835", today - timedelta(days=2), "demo-girona", 0),
            ],
        )
        # Un trajecte anterior del qual no se sap amb quin retard va arribar (la Cartera ho diu així)
        cur.execute(
            "DELETE FROM stop_delays WHERE trip_id = 'demo-R11-0905' AND service_date = %s",
            (today - timedelta(days=4),),
        )
    pg.commit()

    # --- Redis: estacions per a la cerca (bloc 2) ----------------------------
    # Mateix format que escriu ingest/load_gtfs.py (station:{stop_id}, vegeu KEYS.md).
    # L'índex idx:stations el crea load_gtfs.py o, si no hi és, l'API en la primera cerca.
    for sid, name, lat, lon, _ in STATIONS:
        plain = unicodedata.normalize("NFKD", name)
        plain = " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c)).lower()))
        if "barcelona" in plain.split():
            plain += " barna bcn"
        r.hset(f"station:{sid}", mapping={"stop_id": sid, "name": name, "search": plain,
                                          "lines": "R11", "loc": f"{lon},{lat}"})

    # --- Redis: estat en directe (bloc 1) ------------------------------------
    updated = iso(now - timedelta(seconds=20))
    live = {
        "demo-R11-0805": {"status": "en_curs", "delay_s": 420, "next": STATIONS[1], "pos": (41.8650, 2.8120), "speed_kmh": 86},
        "demo-R11-0835": {"status": "programat", "delay_s": 0, "next": STATIONS[0], "pos": STATIONS[0][2:4]},
        "demo-R11-0905": {"status": "cancellat", "delay_s": 0, "next": STATIONS[0], "pos": STATIONS[0][2:4]},
        "demo-R11-1835": {"status": "programat", "delay_s": 0, "next": STATIONS[-1], "pos": STATIONS[-1][2:4]},
    }
    pipe = r.pipeline()
    for tid, s in live.items():
        lat, lon = s["pos"]
        fields = {
            "trip_id": tid,
            "route": "R11",
            "status": s["status"],
            "delay_s": s["delay_s"],
            "next_stop_id": s["next"][0],
            "next_stop_name": s["next"][1],
            "lat": lat,
            "lon": lon,
            "updated_at": updated,
        }
        if "speed_kmh" in s:
            fields["speed_kmh"] = s["speed_kmh"]
        pipe.hset(f"train:{tid}", mapping=fields)
        pipe.expire(f"train:{tid}", LIVE_TTL)
        if s["status"] == "en_curs":
            pipe.geoadd("trains:geo", (lon, lat, tid))

    # --- Redis: reports i viatgers (bloc 3) ----------------------------------
    for rid, alias, category, delay, comment, status, created, confirmations in incidents:
        incident = {
            "report_id": rid,
            "trip_id": "demo-R11-0805",
            "user_id": user_id[alias],
            "alias": alias,
            "category": category,
            "comment": comment,
            "gps_verified": 1,
            "status": status,
            "confirmations": confirmations,
            "denials": 0,
            "created_at": iso(created),
        }
        if delay is not None:
            incident["observed_delay_min"] = delay
        pipe.hset(f"incident:{rid}", mapping=incident)
        pipe.expire(f"incident:{rid}", REPORT_TTL)
        pipe.zadd("trip:demo-R11-0805:reports", {str(rid): int(created.timestamp() * 1000)})
        pipe.xadd(
            "stream:reports",
            {k: incident[k] for k in ("report_id", "trip_id", "user_id", "category", "gps_verified")}
            | {"ts": iso(created)},
            maxlen=100_000,
            approximate=True,
        )
    pipe.expire("trip:demo-R11-0805:reports", REPORT_TTL)
    pipe.sadd("trip:demo-R11-0805:riders", *[user_id[u] for u in riders])
    pipe.expire("trip:demo-R11-0805:riders", REPORT_TTL)

    # --- Redis: trens "ara", els seus avisos i trajectes consultats (bloc 2) ---
    for tid, _, status, delay_s, _ in NOW_TRAINS:
        start = now_starts[tid]
        travelled = max((now - start).total_seconds() / 60, 0)
        nxt = next((s for s in STATIONS if s[4] > travelled), STATIONS[-1]) if status == "en_curs" else STATIONS[0]
        pipe.hset(f"train:{tid}", mapping={
            "trip_id": tid, "route": "R11", "status": status, "delay_s": delay_s,
            "next_stop_id": nxt[0], "next_stop_name": nxt[1], "lat": nxt[2], "lon": nxt[3], "updated_at": updated,
        })
        pipe.expire(f"train:{tid}", LIVE_TTL)
    for rid, tid, alias, category, delay, comment, created in now_incidents:
        incident = {"report_id": rid, "trip_id": tid, "user_id": user_id[alias], "alias": alias, "category": category,
                    "comment": comment, "gps_verified": 1, "status": "per_confirmar", "confirmations": 0,
                    "denials": 0, "created_at": iso(created)}
        if delay is not None:
            incident["observed_delay_min"] = delay
        pipe.hset(f"incident:{rid}", mapping=incident)
        pipe.expire(f"incident:{rid}", REPORT_TTL)
        pipe.zadd(f"trip:{tid}:reports", {str(rid): int(created.timestamp() * 1000)})
        pipe.expire(f"trip:{tid}:reports", REPORT_TTL)
    # Consultats sense guardar (RF-10): un amb trens, un que avui potser ja no en té i un sense cap tren
    # directe (Girona -> Arenys de Mar, de l'horari real: si l'horari de Renfe no s'ha carregat, no surt)
    searches = {"demo-girona>demo-sants": 0, "demo-sants>demo-girona": 1, "79300>79600": 2}
    pipe.zadd(f"user:{user_id['demo']}:searches",
              {member: int((now - timedelta(minutes=10 * order)).timestamp() * 1000) for member, order in searches.items()})

    # Avisos abans de sortir (RF-07): un de ja enviat (el tren que porta +6 min) i un de programat
    # 15 min abans que surti el següent, perquè a la demo se'n vegi arribar un en directe
    sent = {
        "id": f"{now_tickets['demo-R11-ara-1']}-{int(now.timestamp() * 1000)}",
        "ticket_id": now_tickets["demo-R11-ara-1"], "trip_id": "demo-R11-ara-1",
        "title": "El teu tren surt d'aquí 15 min",
        "body": f"R11 {now_starts['demo-R11-ara-1'].astimezone(ZoneInfo('Europe/Madrid')):%H:%M} Girona → Barcelona-Sants"
                " · porta +6 min",
        "tone": "late", "created_at": iso(now - timedelta(minutes=2)),
    }
    pipe.lpush(f"avisos:{user_id['demo']}", json.dumps(sent, ensure_ascii=False))
    pipe.expire(f"avisos:{user_id['demo']}", 2 * 24 * 3600)
    remind_at = now_starts["demo-R11-ara-2"] - timedelta(minutes=15)
    pipe.zadd("reminders:due", {str(now_tickets["demo-R11-ara-2"]): int(remind_at.timestamp() * 1000)})

    # --- Redis: reputació (bloc 4) -------------------------------------------
    pipe.zadd("rep:ranking", {str(user_id[u]): reputation.get(u, 0.5) for u, _ in USERS})

    # --- Redis: dos events d'exemple al feed (bloc 1) ------------------------
    pipe.xadd("stream:feed", {"type": "trip_update", "trip_id": "demo-R11-0805", "route": "R11", "delay_s": 420,
                              "stop_id": "demo-caldes", "status": "en_curs", "ts": updated}, maxlen=100_000, approximate=True)
    pipe.xadd("stream:feed", {"type": "vehicle_position", "trip_id": "demo-R11-0805", "route": "R11",
                              "lat": 41.8650, "lon": 2.8120, "status": "en_curs", "ts": updated}, maxlen=100_000, approximate=True)
    pipe.execute()

    # Avís als que estiguin escoltant (bloc 3 i mapa del bloc 1)
    train = r.hgetall("train:demo-R11-0805")
    r.publish("trip:demo-R11-0805", json.dumps({"type": "estat", "train": train}))
    r.publish("trains:all", json.dumps({"type": "estat", "train": train}))

    print("Dades de prova creades:")
    print(f"  {len(STATIONS)} estacions, {len(TO_BCN) + len(TO_GIRONA)} trens de la R11 (demo-R11-0805 porta +7 min)")
    shown = "la de SEED_PASSWORD" if os.getenv("SEED_PASSWORD") else PASSWORD  # el secret no surt per pantalla
    print(f"  {len(USERS)} usuaris (contrasenya: {shown}): {', '.join(u for u, _ in USERS)}")
    print("  10 trajectes a la cartera de 'demo', 3 check-ins i 2 reports al tren demo-R11-0805")
    print("  Bloc 2: 3 trens que surten ara (+6 min amb 2 avisos, puntual i cancel·lat),")
    print("          2 trajectes propers (un escanejat), 1 anterior sense retard conegut i 3 consultats")
    print("          1 trajecte habitual (feiners 08:05) i un avís programat 15 min abans del tren de "
          f"les {now_starts['demo-R11-ara-2'].astimezone(ZoneInfo('Europe/Madrid')):%H:%M}")
    print(f"  Històric de retards: {HISTORY_WEEKS} setmanes, {delay_samples} mostres a ts:delay:demo-* i stop_delays")
    print(f"  Reputació: demo {reputation['demo']:.2f} (48 reports, 40 encerts), jordi {reputation['jordi']:.2f}, marta {reputation['marta']:.2f}")
    print(f"  Estat en directe a Redis durant {LIVE_TTL // 3600} h")


def main() -> None:
    with psycopg.connect(DATABASE_URL) as pg, redis.Redis.from_url(REDIS_URL, decode_responses=True) as r:
        erase = "--esborrar" in sys.argv
        clean(pg, r, keep_users=not erase)
        if erase:
            print("Dades de prova esborrades.")
            return
        seed(pg, r)


if __name__ == "__main__":
    main()
