"""Bloc 2 · Trajectes habituals (RF-07) i avisos abans de sortir.

PostgreSQL i Redis se substitueixen per funcions falses del repositori.
"""

from datetime import date, datetime, time, timedelta

import pytest

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import HabitualRow, TripRow
from app.services import trajectes as service

TODAY = date(2026, 11, 19)  # dijous
NOW = datetime(2026, 11, 19, 7, 0, tzinfo=service.MADRID)


def _secs(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 3600 + m * 60


def _habitual(id_=1, departure="08:05", weekdays=(0, 1, 2, 3, 4), remind=15):
    h, m = map(int, departure.split(":"))
    return HabitualRow(id_, "79300", "Girona", "71801", "Barcelona-Sants", time(h, m), list(weekdays), remind)


@pytest.fixture
def db(monkeypatch, fake_users):
    """Un horari amb trens a les 07:35, 08:05 i 08:35 cada dia feiner (el cap de setmana no n'hi ha)."""
    fake_users.add("demo", "x")
    state = {"habituals": [], "pending": {}, "days": [], "tickets": [], "reminders": [], "done": set(),
             "deleted": [], "unmarked": []}

    async def find(origin, destination, day, after_s, limit):
        if day.weekday() >= 5:
            return []
        rows = [TripRow(f"t{h.replace(':', '')}-{day.isoformat()}", day, "R11", "0069AA", "Barcelona-Sants",
                        _secs(h), _secs(h) + 79 * 60) for h in ("07:35", "08:05", "08:35")]
        return [r for r in rows if r.departure_s >= after_s][:limit]

    async def live(trip_ids):
        return {}

    async def pending(user_id, day):
        return state["pending"].get(day, [])

    async def mark(habitual_id, day):
        state["days"].append((habitual_id, day))

    async def create_ticket(user_id, habitual_id, trip_id, service_date, origin, destination):
        state["tickets"].append((habitual_id, trip_id, service_date))
        return 100 + len(state["tickets"])

    async def schedule(ticket_id, when_ms):
        state["reminders"].append((ticket_id, when_ms))

    async def create_habitual(user_id, origin, destination, departure, weekdays, remind_min):
        habitual = HabitualRow(7, origin, "Girona", destination, "Barcelona-Sants", departure, weekdays, remind_min)
        state["habituals"].append(habitual)
        return 7

    async def list_habituals(user_id):
        return state["habituals"]

    async def delete_habitual(user_id, habitual_id):
        return habitual_id == 7

    async def get_habitual(user_id, habitual_id):
        return next((h for h in state["habituals"] if h.id == habitual_id), None)

    async def update_habitual(user_id, habitual_id, weekdays, remind_min):
        h = await get_habitual(user_id, habitual_id)
        state["habituals"] = [HabitualRow(h.id, h.origin_id, h.origin_name, h.destination_id, h.destination_name,
                                          h.departure, weekdays, remind_min)]
        return True

    async def habitual_tickets(habitual_id, since):
        return [(101, TODAY, _secs("08:05")), (102, TODAY + timedelta(days=1), _secs("08:05"))]

    async def cancel(ticket_id):
        state["reminders"].append(("cancel", ticket_id))

    async def delete_tickets(user_id, ticket_ids):
        state["deleted"].extend(ticket_ids)

    async def unmark(habitual_id, since, weekdays):
        state["unmarked"].append((habitual_id, since, sorted(weekdays)))

    async def done(user_id, day):
        return (user_id, day) in state["done"]

    async def mark_done(user_id, day):
        state["done"].add((user_id, day))

    for name, fn in [("find_trips", find), ("live_states", live), ("pending_habituals", pending),
                     ("mark_habitual_day", mark), ("create_habitual_ticket", create_ticket),
                     ("schedule_reminder", schedule), ("create_habitual", create_habitual),
                     ("list_habituals", list_habituals), ("delete_habitual", delete_habitual),
                     ("get_habitual", get_habitual), ("update_habitual", update_habitual),
                     ("habitual_tickets_from", habitual_tickets), ("cancel_reminder", cancel),
                     ("habituals_done", done), ("mark_habituals_done", mark_done),
                     ("delete_tickets", delete_tickets), ("unmark_habitual_days", unmark)]:
        monkeypatch.setattr(trajectes_repo, name, fn)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    return state


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


# --- Posar a la cartera el tren de cada habitual ------------------------------------------

def test_todays_and_tomorrows_train_go_to_the_wallet_with_a_reminder(db):
    import asyncio

    db["pending"] = {TODAY: [_habitual()], TODAY + timedelta(days=1): [_habitual()]}
    asyncio.run(service.materialize_habituals(1))
    assert db["tickets"] == [(1, "t0805-2026-11-19", TODAY), (1, "t0805-2026-11-20", date(2026, 11, 20))]
    # Avís 15 min abans de sortir: avui a les 07:50
    assert db["reminders"][0] == (101, _ms(datetime(2026, 11, 19, 7, 50, tzinfo=service.MADRID)))
    assert db["days"] == [(1, TODAY), (1, date(2026, 11, 20))]


def test_a_day_without_that_train_is_marked_anyway(db, monkeypatch):
    import asyncio

    saturday = date(2026, 11, 21)
    db["pending"] = {TODAY + timedelta(days=1): [], saturday: [_habitual(weekdays=[5])]}
    saturday_6am = datetime(2026, 11, 21, 6, 0, tzinfo=service.MADRID)
    monkeypatch.setattr(service, "now_local", lambda: saturday_6am)  # dissabte: no hi ha trens
    asyncio.run(service.materialize_habituals(1))
    assert db["tickets"] == [] and db["days"] == [(1, saturday)]  # no s'hi torna a buscar


def test_no_reminder_when_the_train_has_left_or_it_is_off(db, monkeypatch):
    import asyncio

    db["pending"] = {TODAY: [_habitual(departure="07:35", remind=15), _habitual(2, "08:35", remind=0)]}
    monkeypatch.setattr(service, "now_local", lambda: datetime(2026, 11, 19, 7, 40, tzinfo=service.MADRID))
    asyncio.run(service.materialize_habituals(1))
    assert len(db["tickets"]) == 2 and db["reminders"] == []


def test_reminder_right_away_if_it_is_less_than_the_minutes_before(db, monkeypatch):
    import asyncio

    db["pending"] = {TODAY: [_habitual(departure="07:35", remind=15)]}
    monkeypatch.setattr(service, "now_local", lambda: datetime(2026, 11, 19, 7, 30, tzinfo=service.MADRID))
    asyncio.run(service.materialize_habituals(1))
    assert db["reminders"] == [(101, _ms(datetime(2026, 11, 19, 7, 30, tzinfo=service.MADRID)))]


# --- API dels habituals ---------------------------------------------------------------

def test_create_a_habitual(client, db):
    body = {"origin_stop_id": "79300", "destination_stop_id": "71801", "departure": "08:05",
            "weekdays": [4, 0, 1, 0], "remind_min": 10}
    response = client.post("/habituals", json=body)
    assert response.status_code == 201
    assert response.json() == {
        "id": 7, "origin": {"stop_id": "79300", "name": "Girona"},
        "destination": {"stop_id": "71801", "name": "Barcelona-Sants"},
        "departure": "08:05", "weekdays": [0, 1, 4], "remind_min": 10,
    }


def test_a_habitual_needs_a_train_at_that_time(client, db):
    body = {"origin_stop_id": "79300", "destination_stop_id": "71801", "departure": "08:06", "weekdays": [0]}
    assert client.post("/habituals", json=body).status_code == 422
    weekend = {"origin_stop_id": "79300", "destination_stop_id": "71801", "departure": "08:05", "weekdays": [5, 6]}
    assert client.post("/habituals", json=weekend).status_code == 422  # el cap de setmana no n'hi ha


def test_habitual_validation(client, db):
    base = {"origin_stop_id": "79300", "destination_stop_id": "71801", "departure": "08:05"}
    assert client.post("/habituals", json=base | {"weekdays": []}).status_code == 422
    assert client.post("/habituals", json=base | {"weekdays": [7]}).status_code == 422
    assert client.post("/habituals", json=base | {"weekdays": [0], "remind_min": 500}).status_code == 422
    same = base | {"destination_stop_id": "79300", "weekdays": [0]}
    assert client.post("/habituals", json=same).status_code == 422


def test_delete_a_habitual(client, db):
    db["habituals"] = [_habitual(7)]
    assert client.delete("/habituals/7").status_code == 204
    assert client.delete("/habituals/8").status_code == 404


def test_deleting_a_habitual_removes_its_upcoming_tickets(client, db):
    # Són les 07:00 de dijous: els bitllets d'avui (08:05) i de demà encara no han sortit
    db["habituals"] = [_habitual(7)]
    client.delete("/habituals/7")
    assert db["deleted"] == [101, 102]
    assert ("cancel", 101) in db["reminders"] and ("cancel", 102) in db["reminders"]


# --- Avisos ---------------------------------------------------------------------------

def test_recent_avisos(client, db, monkeypatch):
    aviso = {"id": "101-1", "ticket_id": 101, "trip_id": "t0805", "title": "El teu tren surt d'aquí 15 min",
             "body": "R11 08:05 Girona → Barcelona-Sants · porta +7 min, sortirà a les 08:12", "tone": "late",
             "created_at": "2026-11-19T06:50:00Z"}

    async def recent(user_id, limit):
        assert limit == 10
        return [aviso]

    monkeypatch.setattr(trajectes_repo, "recent_avisos", recent)
    assert client.get("/avisos").json() == [aviso]


def test_adding_a_ticket_schedules_its_reminder(client, db, monkeypatch):
    async def goes(trip_id, origin, destination):
        return True

    async def create(user_id, trip_id, service_date, origin, destination, source="manual"):
        return 55

    async def get(user_id, ticket_id):
        return trajectes_repo.TicketRow(55, "t0805", TODAY, "79300", "Girona", "71801", "Barcelona-Sants", "manual",
                                        "R11", "0069AA", "Barcelona-Sants", _secs("08:05"), _secs("09:24"), None)

    monkeypatch.setattr(trajectes_repo, "trip_goes", goes)
    monkeypatch.setattr(trajectes_repo, "create_ticket", create)
    monkeypatch.setattr(trajectes_repo, "get_ticket", get)
    response = client.post("/tickets", json={"trip_id": "t0805", "origin_stop_id": "79300",
                                              "destination_stop_id": "71801"})
    assert response.status_code == 201 and response.json()["habitual"] is False
    assert db["reminders"] == [(55, _ms(datetime(2026, 11, 19, 7, 50, tzinfo=service.MADRID)))]


# --- Editar un habitual -------------------------------------------------------------

def test_edit_days_and_reminder(client, db):
    db["habituals"] = [_habitual(7, "08:05", (0, 1, 2, 3, 4), 15)]
    response = client.patch("/habituals/7", json={"weekdays": [0, 2, 4], "remind_min": 30})
    assert response.status_code == 200
    assert response.json()["weekdays"] == [0, 2, 4] and response.json()["remind_min"] == 30
    # Els avisos dels bitllets que ja havia posat es tornen a programar: 30 min abans
    assert ("cancel", 101) in db["reminders"] and ("cancel", 102) in db["reminders"]
    assert (101, _ms(datetime(2026, 11, 19, 7, 35, tzinfo=service.MADRID))) in db["reminders"]


def test_edit_only_the_reminder_keeps_the_days(client, db):
    db["habituals"] = [_habitual(7, "08:05", (0, 1), 15)]
    body = client.patch("/habituals/7", json={"remind_min": 0}).json()
    assert body["weekdays"] == [0, 1] and body["remind_min"] == 0
    assert not [r for r in db["reminders"] if r[0] != "cancel"]  # 0 minuts: sense avís


def test_edit_needs_a_train_on_the_new_days(client, db):
    db["habituals"] = [_habitual(7, "08:05", (0,), 15)]
    assert client.patch("/habituals/7", json={"weekdays": [5, 6]}).status_code == 422  # cap de setmana


def test_edit_someone_elses_habitual(client, db):
    assert client.patch("/habituals/99", json={"remind_min": 5}).status_code == 404
    assert client.patch("/habituals/7", json={"departure": "09:00"}).status_code == 422  # l'hora no es pot canviar


# --- Un sol cop al dia i el job ----------------------------------------------------------

def test_only_once_a_day_unless_forced(db):
    import asyncio

    db["pending"] = {TODAY: [_habitual()]}
    asyncio.run(service.materialize_habituals(1))
    assert (1, TODAY) in db["done"]
    db["pending"] = {TODAY: [_habitual(2, "08:35")]}  # un de nou, però ja s'ha fet avui
    asyncio.run(service.materialize_habituals(1))
    assert len(db["tickets"]) == 1
    asyncio.run(service.materialize_habituals(1, force=True))  # quan es crea o es canvia un habitual
    assert len(db["tickets"]) == 2


def test_the_job_does_every_user_and_survives_errors(db, monkeypatch):
    import asyncio

    from app.jobs import habituals as job

    seen = []

    async def users():
        return [1, 2, 3]

    async def materialize(user_id, force=False):
        seen.append(user_id)
        if user_id == 2:
            raise RuntimeError("dades estranyes")

    monkeypatch.setattr(trajectes_repo, "users_with_habituals", users)
    monkeypatch.setattr(service, "materialize_habituals", materialize)
    assert asyncio.run(job.run_once()) == 3
    assert seen == [1, 2, 3]  # el 2 falla, però el 3 es fa igualment


def test_removing_a_day_removes_its_upcoming_ticket(client, db):
    # De dilluns a divendres; es treu el divendres (demà): el bitllet de demà fora, el d'avui (dijous) es queda
    db["habituals"] = [_habitual(7, "08:05", (0, 1, 2, 3, 4), 15)]
    assert client.patch("/habituals/7", json={"weekdays": [0, 1, 2, 3]}).status_code == 200
    assert db["deleted"] == [102]
    assert ("cancel", 102) in db["reminders"] and ("cancel", 101) not in db["reminders"]
    # El divendres s'oblida a habitual_days: si s'hi torna a posar, el tren tornarà a la cartera
    assert db["unmarked"] == [(7, TODAY, [0, 1, 2, 3])]


def test_a_ticket_that_has_left_stays(client, db, monkeypatch):
    # Ja són les 09:00: el d'avui (08:05) ha sortit i es queda a "Anteriors" encara que es tregui el dijous
    monkeypatch.setattr(service, "now_local", lambda: datetime(2026, 11, 19, 9, 0, tzinfo=service.MADRID))
    db["habituals"] = [_habitual(7, "08:05", (0, 1, 2, 3, 4), 15)]
    client.patch("/habituals/7", json={"weekdays": [0, 1, 2]})
    assert db["deleted"] == [102]  # només el de demà (divendres)


def test_changing_only_the_reminder_removes_nothing(client, db):
    db["habituals"] = [_habitual(7, "08:05", (0, 1, 2, 3, 4), 15)]
    client.patch("/habituals/7", json={"remind_min": 5})
    assert db["deleted"] == [] and db["unmarked"] == []
