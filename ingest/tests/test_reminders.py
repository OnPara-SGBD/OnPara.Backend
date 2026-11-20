"""Proves del worker d'avisos (bloc 2 · RF-07): el missatge i la cua, sense Redis ni PostgreSQL de veritat.

Executa-les amb:  docker compose run --rm reminders pytest
"""

from datetime import date, datetime, timezone

from workers.reminders import build_aviso, send_due

TICKET = {"id": 42, "trip_id": "t0805", "service_date": date(2026, 11, 19), "origin": "Girona",
          "destination": "Barcelona-Sants", "route": "R11", "departure_s": 8 * 3600 + 5 * 60}
NOW = datetime(2026, 11, 19, 6, 50, tzinfo=timezone.utc)  # 07:50 a Catalunya, 15 min abans


def test_late_train():
    aviso = build_aviso(TICKET, {"status": "programat", "delay_s": "420"}, NOW)
    assert aviso["title"] == "El teu tren surt d'aquí 15 min"
    assert aviso["body"] == "R11 08:05 Girona → Barcelona-Sants · porta +7 min, sortirà a les 08:12"
    assert aviso["tone"] == "late" and aviso["ticket_id"] == 42 and aviso["created_at"] == "2026-11-19T06:50:00Z"


def test_on_time_and_without_live_data():
    assert build_aviso(TICKET, {"delay_s": "30"}, NOW)["body"].endswith("de moment va puntual")
    unknown = build_aviso(TICKET, {}, NOW)
    assert unknown["tone"] == "unknown" and unknown["body"].endswith("encara no hi ha dades en directe")


def test_cancelled_train():
    aviso = build_aviso(TICKET, {"status": "cancellat", "delay_s": "0"}, NOW)
    assert aviso["title"] == "El teu tren de les 08:05 està cancel·lat" and aviso["tone"] == "cancelled"


def test_train_after_midnight_of_the_service_day():
    late_night = TICKET | {"departure_s": 24 * 3600 + 40 * 60}  # "24:40" a l'horari de Renfe
    now = datetime(2026, 11, 19, 23, 30, tzinfo=timezone.utc)   # 00:30 del dia 20 a Catalunya
    assert build_aviso(late_night, {}, now)["title"] == "El teu tren surt d'aquí 10 min"


class FakeRedis:
    def __init__(self, due):
        self.due, self.sent = dict(due), []

    def zrangebyscore(self, key, low, high, start, num):
        return [m for m, score in sorted(self.due.items(), key=lambda x: x[1]) if score <= high][start:start + num]

    def zrem(self, key, member):
        return 1 if self.due.pop(member, None) is not None else 0

    def hgetall(self, key):
        return {"delay_s": "0"}

    def pipeline(self):
        return self

    def lpush(self, key, value):
        self.sent.append(("lpush", key))

    def ltrim(self, *args):
        pass

    def expire(self, *args):
        pass

    def publish(self, channel, value):
        self.sent.append(("publish", channel))

    def execute(self):
        pass


class FakePg:
    def execute(self, sql, params):
        ticket_id = params[0]
        row = (ticket_id, 3, "t0805", date(2026, 11, 19), "Girona", "Barcelona-Sants", "R11", 8 * 3600 + 5 * 60)
        return type("Cursor", (), {"fetchone": lambda self: row if ticket_id != 99 else None})()


def test_only_due_reminders_are_sent_once():
    now_ms = int(NOW.timestamp() * 1000)
    r = FakeRedis({"42": now_ms - 1000, "43": now_ms + 60_000, "99": now_ms - 5})
    assert send_due(r, FakePg(), NOW) == 1                   # el 99 ja no és a la cartera
    assert r.sent == [("lpush", "avisos:3"), ("publish", "user:3:avisos")]
    assert list(r.due) == ["43"]                             # el de més tard es queda a la cua
    assert send_due(r, FakePg(), NOW) == 0                   # no es torna a enviar
