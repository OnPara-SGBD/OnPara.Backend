"""Worker de reputació (bloc 4 · RF-24, RF-25, RF-26, RF-27).

Llegeix stream:reports amb el consumer group "reputation" i decideix si cada report
era cert. Funciona en dos passos:

1. Quan entra un report, s'apunta a la cua rep:pending (Sorted Set: membre =
   report_id, puntuació = hora en ms en què s'ha de comprovar).
2. Cada pocs segons es miren els reports de la cua:
   - Retard, puntual i cancel·lat: Renfe ho pot comprovar. Uns minuts després es
     compara amb el retard oficial de la Time Series ts:delay:{trip_id} (RF-24).
   - Ple, aturat, sense clima i incidència: Renfe no ho sap. Es decideix pels vots
     dels altres viatgers, cadascun ponderat per la seva reputació (RF-25); qui
     ha fet check-in amb GPS verificat pesa el doble, i el report de qui escriu des
     del tren també (RF-26). Si ningú vota prou en 30 minuts, no es decideix res.

Quan es decideix: el report passa a "fiable" o "descartat" (RF-27), es guarda el
moviment de punts a reputation_events, es recalcula la reputació (encerts + 1) /
(comprovats + 2) i s'escriu a rep:ranking, i s'avisa pel canal trip:{trip_id}.

S'executa com un servei del docker-compose (reputation).
"""

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import psycopg
import redis

from common.config import DATABASE_URL, REDIS_URL
from workers._group import consume, redis_client

log = logging.getLogger("reputation")

# Quan es comprova cada report (es poden canviar per variable d'entorn per provar-ho)
VERIFY_AFTER_S = int(os.getenv("REPUTATION_VERIFY_AFTER_S", "600"))    # 10 min: el que diu Renfe
VOTES_WINDOW_S = int(os.getenv("REPUTATION_VOTES_WINDOW_S", "1800"))   # 30 min: temps per votar
CHECK_EVERY_S = 5                                     # cada quant mira si hi ha algun report que ja toca
# Si un report encara no es pot decidir (Renfe no en té dades o falten vots), quan s'hi torna.
# 30 s normalment; amb finestres curtes de demo, més sovint.
RECHECK_S = min(30, max(5, VOTES_WINDOW_S // 4))

LATE_MIN = 5              # a partir d'aquí el tren "va tard" (el mateix que les estadístiques)
CONSENSUS_MIN_WEIGHT = 2.0  # pes dels vots necessari per decidir (p. ex. 3 viatgers normals)
GPS_FACTOR = 2.0          # "Viatger verificat: el teu report pesa el doble" (disseny, RF-26)
NEW_USER_REPUTATION = 0.5

VERIFIABLE = {"retard", "puntual", "cancellat"}
LABELS = {
    "puntual": "Puntual", "retard": "Retard", "ple": "Ple", "aturat": "Aturat",
    "sense_clima": "Sense clima", "incidencia": "Incidència", "cancellat": "Cancel·lat",
}


# --- Decisions (funcions pures: es poden provar sense Redis ni PostgreSQL) ----------

@dataclass(frozen=True)
class Decision:
    hit: bool    # el report era cert
    reason: str  # el motiu que veurà l'usuari al seu perfil


def decide_with_renfe(category: str, observed_min: int | None, official_min: int | None,
                      cancelled: bool) -> Decision | None:
    """Compara el report amb el que diu Renfe. None si Renfe no en té dades."""
    if category == "cancellat":
        if cancelled:
            return Decision(True, "Renfe ha confirmat la cancel·lació")
        if official_min is None:
            return None
        return Decision(False, "Renfe no va cancel·lar el tren")
    if official_min is None:
        return None
    if category == "puntual":
        if official_min < LATE_MIN:
            return Decision(True, "Renfe ha confirmat que anava puntual")
        return Decision(False, f"Vas dir puntual i anava +{official_min} min")
    # retard
    if official_min < LATE_MIN:
        return Decision(False, "Renfe no va registrar el retard que vas dir")
    if observed_min is not None and abs(observed_min - official_min) > max(3, round(official_min * 0.3)):
        return Decision(False, f"Renfe deia +{official_min} min i vas dir +{observed_min}")
    return Decision(True, "Renfe ha confirmat el teu retard")


def decide_with_votes(category: str, author_weight: float, votes: list[tuple[int, float]]) -> Decision | None:
    """Consens ponderat (RF-25). votes = [(+1 o -1, pes del votant)]. None si encara no hi ha prou vots."""
    yes = author_weight + sum(w for v, w in votes if v > 0)
    no = sum(w for v, w in votes if v < 0)
    n_yes = sum(1 for v, _ in votes if v > 0)
    n_no = sum(1 for v, _ in votes if v < 0)
    label = LABELS.get(category, category)
    if yes >= CONSENSUS_MIN_WEIGHT and yes >= 2 * no and n_yes > 0:
        return Decision(True, f"{n_yes} {'viatger ha' if n_yes == 1 else 'viatgers han'} confirmat «{label}»")
    if no >= CONSENSUS_MIN_WEIGHT and no > yes:
        return Decision(False, f"{n_no} {'viatger ha' if n_no == 1 else 'viatgers han'} desmentit «{label}»")
    return None


def reputation_formula(hits: int, evaluated: int) -> float:
    return round((hits + 1) / (evaluated + 2), 4)  # RF-23


# --- Accés a dades -----------------------------------------------------------------

@dataclass(frozen=True)
class Report:
    id: int
    user_id: int
    trip_id: str
    service_date: object
    category: str
    observed_min: int | None
    gps_verified: bool
    status: str
    created_at: datetime


def load_report(pg: psycopg.Connection, report_id: int) -> Report | None:
    row = pg.execute(
        "SELECT id, user_id, trip_id, service_date, category, observed_delay_min, gps_verified, status, created_at "
        "FROM reports WHERE id = %s",
        (report_id,),
    ).fetchone()
    return Report(*row) if row else None


def already_evaluated(pg: psycopg.Connection, report_id: int) -> bool:
    return pg.execute("SELECT 1 FROM reputation_events WHERE report_id = %s", (report_id,)).fetchone() is not None


def official_delay_min(r: redis.Redis, trip_id: str, around: datetime) -> int | None:
    """Retard oficial més alt entre 5 min abans del report i VERIFY_AFTER_S després (Time Series)."""
    start = int(around.timestamp() * 1000) - 5 * 60 * 1000
    end = int(around.timestamp() * 1000) + VERIFY_AFTER_S * 1000
    try:
        samples = r.ts().range(f"ts:delay:{trip_id}", start, end)
    except redis.ResponseError:
        samples = []
    if samples:
        return round(max(value for _, value in samples) / 60)
    live = r.hget(f"train:{trip_id}", "delay_s")  # si encara no hi ha històric, l'estat en directe
    return round(int(float(live)) / 60) if live is not None else None


def is_cancelled(r: redis.Redis, trip_id: str) -> bool:
    return r.hget(f"train:{trip_id}", "status") == "cancellat"


def reputations(r: redis.Redis, user_ids: list[int]) -> dict[int, float]:
    if not user_ids:
        return {}
    scores = r.zmscore("rep:ranking", [str(u) for u in user_ids])
    return {u: (s if s is not None else NEW_USER_REPUTATION) for u, s in zip(user_ids, scores)}


def weighted_votes(pg: psycopg.Connection, r: redis.Redis, report: Report) -> tuple[float, list[tuple[int, float]]]:
    """Pes de l'autor i de cada vot: reputació x2 si té el GPS verificat en aquest tren."""
    rows = pg.execute(
        """
        SELECT v.user_id, v.vote, COALESCE(c.gps_verified, false)
          FROM report_votes v
          LEFT JOIN checkins c
            ON c.user_id = v.user_id AND c.trip_id = %s AND c.service_date = %s
         WHERE v.report_id = %s
        """,
        (report.trip_id, report.service_date, report.id),
    ).fetchall()
    reps = reputations(r, [report.user_id] + [row[0] for row in rows])
    author = reps[report.user_id] * (GPS_FACTOR if report.gps_verified else 1)
    return author, [(vote, reps[uid] * (GPS_FACTOR if gps else 1)) for uid, vote, gps in rows]


def apply(pg: psycopg.Connection, r: redis.Redis, report: Report, decision: Decision) -> None:
    """Guarda la decisió a PostgreSQL i Redis i avisa la pantalla del tren."""
    status = "fiable" if decision.hit else "descartat"
    with pg.transaction():
        pg.execute(
            "INSERT INTO reputation_events (user_id, report_id, delta, reason) VALUES (%s, %s, %s, %s)",
            (report.user_id, report.id, 1 if decision.hit else -1, decision.reason),
        )
        pg.execute("UPDATE reports SET status = %s WHERE id = %s AND status = 'per_confirmar'", (status, report.id))
        evaluated, hits = pg.execute(
            "SELECT count(*), count(*) FILTER (WHERE delta > 0) FROM reputation_events WHERE user_id = %s",
            (report.user_id,),
        ).fetchone()
    reputation = reputation_formula(hits, evaluated)

    pipe = r.pipeline()
    pipe.zadd("rep:ranking", {str(report.user_id): reputation})
    key = f"incident:{report.id}"
    pipe.exists(key)
    pipe.hmget(key, "confirmations", "denials")
    _, exists, counts = pipe.execute()
    if exists:
        r.hset(key, "status", status)
    r.publish(
        f"trip:{report.trip_id}",
        json.dumps({
            "type": "vots",
            "report_id": report.id,
            "confirmations": int(counts[0] or 0),
            "denials": int(counts[1] or 0),
            "status": status,
        }),
    )
    log.info("Report %s (%s, usuari %s): %s -> reputació %.2f · %s",
             report.id, report.category, report.user_id, status, reputation, decision.reason)


# --- Bucle ---------------------------------------------------------------------------

def enqueue(r: redis.Redis, event: dict[str, str]) -> None:
    """Apunta el report a la cua rep:pending amb l'hora en què s'ha de comprovar."""
    when = datetime.fromisoformat(event["ts"].replace("Z", "+00:00"))
    # Renfe: quan ja hi pugui haver la dada. Vots: aviat, per decidir tan bon punt n'hi hagi prou.
    wait = VERIFY_AFTER_S if event.get("category") in VERIFIABLE else RECHECK_S
    r.zadd("rep:pending", {event["report_id"]: int((when.timestamp() + wait) * 1000)}, nx=True)


def check_pending(pg: psycopg.Connection, r: redis.Redis) -> None:
    """Comprova els reports als quals ja els toca (puntuació de rep:pending <= ara)."""
    now_ms = int(time.time() * 1000)
    for member, _due_ms in r.zrangebyscore("rep:pending", "-inf", now_ms, withscores=True):
        report = load_report(pg, int(member))
        if report is None or already_evaluated(pg, report.id):
            r.zrem("rep:pending", member)  # report esborrat o ja comprovat
            continue
        deadline_ms = int(report.created_at.timestamp() * 1000) + max(VOTES_WINDOW_S, VERIFY_AFTER_S) * 1000

        decision = None
        if report.category in VERIFIABLE:
            decision = decide_with_renfe(
                report.category, report.observed_min,
                official_delay_min(r, report.trip_id, report.created_at), is_cancelled(r, report.trip_id),
            )
        if decision is None:  # Renfe no ho pot saber (o no en té dades): decideixen els vots
            author, votes = weighted_votes(pg, r, report)
            decision = decide_with_votes(report.category, author, votes)

        if decision is not None:
            if r.zrem("rep:pending", member):  # només un worker el processa
                apply(pg, r, report, decision)
        elif now_ms >= deadline_ms:
            r.zrem("rep:pending", member)  # ha passat el temps i no s'ha pogut decidir: sense canvis
            log.info("Report %s (%s): sense prou dades per decidir-lo", report.id, report.category)
        else:
            # Encara no es pot decidir: es torna a mirar d'aquí a RECHECK_S (XX: només si encara hi és)
            r.zadd("rep:pending", {member: now_ms + RECHECK_S * 1000}, xx=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    r = redis_client(REDIS_URL)
    pg = psycopg.connect(DATABASE_URL, autocommit=True)
    log.info("Worker de reputació en marxa: Renfe després de %ss, vots durant %ss", VERIFY_AFTER_S, VOTES_WINDOW_S)

    last_check = 0.0

    def idle() -> None:
        nonlocal last_check
        if time.monotonic() - last_check >= CHECK_EVERY_S:
            check_pending(pg, r)
            last_check = time.monotonic()

    consume(r, "stream:reports", "reputation", os.getenv("HOSTNAME", "reputation-1"),
            lambda e: enqueue(r, e), idle=idle, block_ms=CHECK_EVERY_S * 1000)


if __name__ == "__main__":
    main()
