"""Proves del bloc 2: cerca d'estacions, trens d'un trajecte i cartera.

Executa-les amb:  docker compose exec api pytest
"""

from datetime import date, datetime, timedelta

import pytest

from app.repositories import trajectes_repo
from app.repositories.trajectes_repo import TripRow
from app.services import trajectes as service

TODAY = date(2026, 11, 19)
NOW = datetime(2026, 11, 19, 8, 10, tzinfo=service.MADRID)  # dijous, 08:10


# --- Cerca d'estacions (RF-04) ---------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("Maçanet-Massanes", "macanet massanes"),
        ("  BARCELONA   Sants ", "barcelona sants"),
        ("Cerdanyola-Universitat", "cerdanyola universitat"),
        ("Sant Vicenç de Calders", "sant vicenc de calders"),
        ("Col·legi", "collegi"),
    ],
)
def test_normalize(text, expected):
    assert service.normalize(text) == expected


def test_station_query_tolerates_typos_and_partial_words():
    assert service.station_query("Barna Sants") == "(barna*|%barna%) (sants*|%sants%)"
    assert service.station_query("gi") == "(gi*)"                     # mentre escriu
    assert service.station_query("granollers") == "(granollers*|%granollers%|%%granollers%%)"


def test_station_query_ignores_symbols_and_single_letters():
    assert service.station_query("a") is None
    assert service.station_query("*%@") is None
    assert service.station_query("Sant Celoni (R2)") == "(sant*|%sant%) (celoni*|%celoni%) (r2*)"


def test_stations_endpoint(client, monkeypatch):
    seen = {}

    async def fake_search(query, limit):
        seen["query"] = query
        return [{"stop_id": "71801", "name": "Barcelona-Sants", "lines": "R11,R2"}]

    monkeypatch.setattr(trajectes_repo, "search_stations", fake_search)
    response = client.get("/stations", params={"q": "barna sants"})
    assert response.status_code == 200
    assert response.json() == [{"stop_id": "71801", "name": "Barcelona-Sants", "lines": ["R11", "R2"]}]
    assert seen["query"] == "(barna*|%barna%) (sants*|%sants%)"


def test_stations_endpoint_needs_text(client):
    assert client.get("/stations", params={"q": ""}).status_code == 422


def test_near_stations_closest_first_and_real_ones_win(client, monkeypatch):
    asked = []

    async def near(lat, lon, km, limit):
        asked.append((lat, lon, km))
        return [
            {"stop_id": "demo-girona", "name": "Girona", "lines": "R11", "dist": "256.87"},
            {"stop_id": "79300", "name": "Girona", "lines": "R11,RG1", "dist": "263"},
            {"stop_id": "79205", "name": "Fornells de la Selva", "lines": "R11", "dist": "5071.3"},
        ]

    monkeypatch.setattr(trajectes_repo, "near_stations", near)
    body = client.get("/stations/near", params={"lat": 41.98, "lon": 2.82}).json()
    # La Girona de prova (demo-) no surt perquè n'hi ha una de real amb el mateix nom
    assert [(s["stop_id"], s["distance_m"]) for s in body] == [("79300", 263), ("79205", 5071)]
    assert body[0]["lines"] == ["R11", "RG1"]
    assert asked == [(41.98, 2.82, 15)]


def test_near_stations_needs_valid_coordinates(client):
    assert client.get("/stations/near", params={"lat": 120, "lon": 2}).status_code == 422


def test_popular_stations(client, monkeypatch):
    async def popular(limit):
        return [{"stop_id": "71801", "name": "Barcelona-Sants", "lines": "R11,R2", "searches": "12"}]

    monkeypatch.setattr(trajectes_repo, "popular_stations", popular)
    assert client.get("/stations/popular").json() == [
        {"stop_id": "71801", "name": "Barcelona-Sants", "lines": ["R11", "R2"], "searches": 12}
    ]


@pytest.fixture(autouse=True)
def no_habituals_nor_reminders(monkeypatch):
    """Aquests tests no són dels habituals (test_habituals.py): cap habitual pendent i avisos sense Redis."""
    scheduled = []

    async def pending(user_id, day):
        return []

    async def schedule(ticket_id, when_ms):
        scheduled.append(("schedule", ticket_id, when_ms))

    async def cancel(ticket_id):
        scheduled.append(("cancel", ticket_id))

    async def done(user_id, day):
        return True  # avui ja s'han posat a la cartera

    monkeypatch.setattr(trajectes_repo, "pending_habituals", pending)
    monkeypatch.setattr(trajectes_repo, "habituals_done", done)
    monkeypatch.setattr(trajectes_repo, "schedule_reminder", schedule)
    monkeypatch.setattr(trajectes_repo, "cancel_reminder", cancel)
    return scheduled


# --- Trens d'un trajecte (RF-05) -------------------------------------------------

def test_hhmm_handles_gtfs_hours_after_midnight():
    assert service.hhmm(8 * 3600 + 5 * 60) == "08:05"
    assert service.hhmm(24 * 3600 + 40 * 60) == "00:40"


def test_at_moves_gtfs_hours_after_midnight_to_the_next_day():
    assert service.at(TODAY, 25 * 3600) == datetime(2026, 11, 20, 1, 0, tzinfo=service.MADRID)


def _row(trip_id, hhmm_from, hhmm_to, day=TODAY):
    def secs(value):
        h, m = map(int, value.split(":"))
        return h * 3600 + m * 60

    return TripRow(trip_id, day, "R11", "0069AA", "Barcelona-Sants", secs(hhmm_from), secs(hhmm_to))


@pytest.fixture
def fake_trips(monkeypatch):
    """Horari: 07:35, 08:05 (porta +7 min), 08:35 i 09:05 de Girona a Barcelona-Sants."""
    calls = []

    async def find(origin, destination, day, after_s, limit):
        calls.append((day, after_s))
        if day != TODAY:
            return []
        rows = [_row("t0735", "07:35", "08:54"), _row("t0805", "08:05", "09:24"),
                _row("t0835", "08:35", "09:54"), _row("t0905", "09:05", "10:26")]
        return [r for r in rows if r.departure_s >= after_s][:limit]

    async def live(trip_ids):
        return {"t0805": {"status": "en_curs", "delay_s": "420", "updated_at": "2026-11-19T07:09:40Z"}}

    async def remember(user_id, origin, destination):
        calls.append(("search", user_id, origin, destination))

    async def count(user_id, origin, destination):
        calls.append(("search", "popular", origin, destination))

    monkeypatch.setattr(trajectes_repo, "find_trips", find)
    monkeypatch.setattr(trajectes_repo, "live_states", live)
    monkeypatch.setattr(trajectes_repo, "add_recent_search", remember)
    monkeypatch.setattr(trajectes_repo, "count_search", count)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    return calls


def test_trips_from_now_keep_a_delayed_train_that_has_not_left(client, fake_trips, fake_users):
    fake_users.add("demo", "x")
    body = client.get("/trips", params={"from": "79300", "to": "71801"}).json()
    # 07:35 ja ha marxat; 08:05 havia de sortir fa 5 min però porta +7: encara hi ets a temps
    assert [t["trip_id"] for t in body] == ["t0805", "t0835", "t0905"]
    first = body[0]
    assert first["departure"] == "08:05" and first["arrival"] == "09:24" and first["duration_min"] == 79
    assert first["live"]["delay_s"] == 420
    assert body[1]["live"] is None
    # També es miren els trens de matinada del servei d'ahir (hores de més de 24:00)
    assert (TODAY - timedelta(days=1), 7 * 3600 + 40 * 60 + 24 * 3600) in fake_trips


def test_asking_for_one_train_skips_the_ones_that_have_left(fake_trips, monkeypatch):
    # Són les 08:40: la base de dades torna el de les 08:35 (es mira 30 min enrere pels que van tard),
    # però ja ha marxat. Amb limit=1 (el proper tren dels consultats i de /trips/next) no ha de
    # quedar buit, sinó donar el següent: el de les 09:05
    import asyncio

    monkeypatch.setattr(service, "now_local", lambda: NOW.replace(minute=40))
    trips = asyncio.run(service.find_trips("79300", "71801", limit=1))
    assert [t.trip_id for t in trips] == ["t0905"]


def test_trips_are_remembered_for_the_user(client, fake_trips, fake_users):
    fake_users.add("demo", "x")
    client.get("/trips", params={"from": "79300", "to": "71801"})
    assert ("search", 1, "79300", "71801") in fake_trips
    assert ("search", "popular", "79300", "71801") in fake_trips  # i compta per a les més buscades


def test_trips_of_another_day_start_at_midnight(client, fake_trips, fake_users):
    fake_users.add("demo", "x")
    client.get("/trips", params={"from": "79300", "to": "71801", "date": "2026-11-20"})
    assert (date(2026, 11, 20), 0) in fake_trips


def test_trips_from_a_chosen_day_and_hour(client, fake_trips, fake_users):
    # Com al web de Renfe: dia 20 a partir de les 08:30
    fake_users.add("demo", "x")
    client.get("/trips", params={"from": "79300", "to": "71801", "date": "2026-11-20", "after": "08:30"})
    assert (date(2026, 11, 20), 8 * 3600 + 30 * 60) in fake_trips
    assert (date(2026, 11, 19), 8 * 3600 + 30 * 60 + 24 * 3600) in fake_trips  # matinada del servei d'abans


def test_trips_today_from_an_earlier_hour_include_trains_that_have_left(client, fake_trips, fake_users):
    # Són les 08:10, però vull veure els de les 07:00: també surt el de les 07:35, que ja ha marxat
    fake_users.add("demo", "x")
    body = client.get("/trips", params={"from": "79300", "to": "71801", "after": "07:00"}).json()
    assert [t["trip_id"] for t in body] == ["t0735", "t0805", "t0835", "t0905"]


def test_next_trip_looks_at_the_following_days(client, fake_trips, fake_users):
    # Avui (dijous 19) a partir de les 20:00 ja no n'hi ha; el fals horari només té trens el dia 19,
    # així que tampoc els dies següents: no n'hi ha cap
    body = client.get("/trips/next", params={"from": "79300", "to": "71801", "after": "20:00"})
    assert body.status_code == 200 and body.json() is None
    days = sorted({c[0] for c in fake_trips if c[0] != "search"})
    assert days[0] == TODAY - timedelta(days=1) and days[-1] == TODAY + timedelta(days=13)  # 14 dies


def test_next_trip_is_the_first_one_from_that_hour(client, fake_trips, fake_users):
    body = client.get("/trips/next", params={"from": "79300", "to": "71801", "after": "08:20"}).json()
    assert body["trip_id"] == "t0835" and body["departure"] == "08:35"


def test_next_trip_on_a_later_day(client, fake_trips, fake_users):
    # El dia 18 a partir de les 23:00 no n'hi ha cap. El 19 és avui (són les 08:10): es busca des d'ara,
    # i el primer és el de les 08:05, que porta +7 min i encara no ha sortit
    body = client.get("/trips/next", params={"from": "79300", "to": "71801", "date": "2026-11-18", "after": "23:00"})
    assert body.json()["trip_id"] == "t0805" and body.json()["service_date"] == "2026-11-19"


def test_trips_hour_must_be_valid(client, fake_trips, fake_users):
    assert client.get("/trips", params={"from": "79300", "to": "71801", "after": "25:99"}).status_code == 422


def test_visitors_can_search_trips_without_an_account(client, fake_trips, fake_users, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "auth_demo_fallback", False)
    response = client.get("/trips", params={"from": "79300", "to": "71801"})
    assert response.status_code == 200
    assert not [c for c in fake_trips if c[0] == "search"]  # sense usuari, no es recorda res


def test_trips_need_two_different_stations(client, fake_trips, fake_users):
    assert client.get("/trips", params={"from": "79300", "to": "79300"}).status_code == 422
    assert client.get("/trips", params={"from": "79300"}).status_code == 422


# --- Cartera (RF-06, RF-09) --------------------------------------------------------

def _ticket(id_, trip_id, day, dep, arr, final=None, trip_known=True):
    def secs(value):
        h, m = map(int, value.split(":"))
        return h * 3600 + m * 60

    return trajectes_repo.TicketRow(
        id_, trip_id, day, "79300", "Girona", "71801", "Barcelona-Sants", "manual",
        "R11" if trip_known else None, "0069AA" if trip_known else None, "Barcelona-Sants" if trip_known else None,
        secs(dep) if trip_known else None, secs(arr) if trip_known else None, final,
    )


@pytest.fixture
def fake_wallet(monkeypatch):
    rows = [
        _ticket(1, "t0805", TODAY, "08:05", "09:24"),                         # en curs, porta +7
        _ticket(2, "t1835", TODAY, "18:35", "19:54"),                         # aquesta tarda
        _ticket(3, "t0705", TODAY, "07:05", "08:05"),                         # ja ha arribat
        _ticket(4, "t0805", TODAY - timedelta(days=1), "08:05", "09:24", final=720),  # ahir, +12
        _ticket(5, "t0905", TODAY + timedelta(days=1), "09:05", "10:24"),     # demà
    ]
    live_asked = []

    async def list_tickets(user_id, since):
        return rows

    async def live(trip_ids):
        live_asked.extend(trip_ids)
        return {"t0805": {"status": "en_curs", "delay_s": "420", "next_stop_id": "79203",
                          "next_stop_name": "Caldes de Malavella", "updated_at": "2026-11-19T07:09:40Z"}}

    async def stop_time(trip_id, stop_id):
        return 8 * 3600 + 19 * 60

    async def report_counts(trip_ids, since_ms):
        live_asked.append(("reports", tuple(trip_ids), since_ms))
        return {"t0805": 2}

    monkeypatch.setattr(trajectes_repo, "list_tickets", list_tickets)
    monkeypatch.setattr(trajectes_repo, "live_states", live)
    monkeypatch.setattr(trajectes_repo, "stop_time", stop_time)
    monkeypatch.setattr(trajectes_repo, "recent_report_counts", report_counts)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    return live_asked


def test_wallet_puts_todays_train_first_then_upcoming_then_past(client, fake_wallet, fake_users):
    fake_users.add("demo", "x")
    body = client.get("/tickets").json()
    assert [(t["id"], t["when"]) for t in body] == [
        (1, "avui"), (2, "proper"), (5, "proper"), (3, "anterior"), (4, "anterior"),
    ]
    today = body[0]
    assert today["live"]["delay_s"] == 420
    assert today["next_stop_scheduled"] == "08:19"          # "Propera parada 08:19 -> 08:26"
    assert body[4]["final_delay_s"] == 720 and body[4]["live"] is None   # RF-09: va arribar +12
    # L'estat en directe (train:{trip_id}) només es demana per als trens d'avui
    assert sorted(t for t in fake_wallet if isinstance(t, str)) == ["t0705", "t0805", "t1835"]


def test_wallet_shows_how_many_reports_todays_trains_have(client, fake_wallet, fake_users):
    fake_users.add("demo", "x")
    body = {t["id"]: t for t in client.get("/tickets").json()}
    assert body[1]["reports"] == 2      # el de les 08:05 té 2 avisos dels viatgers
    assert body[2]["reports"] == 0
    assert body[5]["reports"] == 0      # demà: els reports d'avui no parlen d'aquest viatge
    # Només es pregunta pels trens d'avui que queden, i pels avisos de les últimes 3 hores
    asked = [c for c in fake_wallet if isinstance(c, tuple)]
    assert asked == [("reports", ("t0805", "t1835"), int((NOW - timedelta(hours=3)).timestamp() * 1000))]


def test_a_train_that_is_no_longer_in_the_timetable_still_shows(client, fake_users, monkeypatch):
    fake_users.add("demo", "x")

    async def list_tickets(user_id, since):
        return [_ticket(1, "vell", TODAY - timedelta(days=3), "", "", trip_known=False)]

    async def live(trip_ids):
        return {}

    monkeypatch.setattr(trajectes_repo, "list_tickets", list_tickets)
    monkeypatch.setattr(trajectes_repo, "live_states", live)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    body = client.get("/tickets").json()
    assert body[0]["when"] == "anterior" and body[0]["departure"] is None and body[0]["route"] is None


@pytest.fixture
def fake_new_ticket(monkeypatch):
    created = []

    async def goes(trip_id, origin, destination):
        return (origin, destination) == ("79300", "71801")

    async def create(user_id, trip_id, service_date, origin, destination, source="manual"):
        if created:
            raise trajectes_repo.TicketExists(trip_id)
        created.append((user_id, trip_id, service_date))
        return 1

    async def get(user_id, ticket_id):
        return _ticket(1, "t0905", TODAY, "09:05", "10:24")

    async def live(trip_ids):
        return {}

    monkeypatch.setattr(trajectes_repo, "trip_goes", goes)
    monkeypatch.setattr(trajectes_repo, "create_ticket", create)
    monkeypatch.setattr(trajectes_repo, "get_ticket", get)
    monkeypatch.setattr(trajectes_repo, "live_states", live)
    monkeypatch.setattr(service, "now_local", lambda: NOW)
    return created


def test_add_ticket_saves_today_by_default(client, fake_new_ticket, fake_users):
    fake_users.add("demo", "x")
    body = {"trip_id": "t0905", "origin_stop_id": "79300", "destination_stop_id": "71801"}
    response = client.post("/tickets", json=body)
    assert response.status_code == 201
    assert response.json()["when"] == "proper"
    assert fake_new_ticket == [(1, "t0905", TODAY)]
    assert client.post("/tickets", json=body).status_code == 409   # ja el té


def test_add_ticket_checks_the_train_does_that_trip(client, fake_new_ticket, fake_users):
    fake_users.add("demo", "x")
    backwards = {"trip_id": "t0905", "origin_stop_id": "71801", "destination_stop_id": "79300"}
    assert client.post("/tickets", json=backwards).status_code == 404
    extra = {"trip_id": "t0905", "origin_stop_id": "79300", "destination_stop_id": "71801", "user_id": 2}
    assert client.post("/tickets", json=extra).status_code == 422   # no es pot posar a la d'un altre


def test_delete_only_my_tickets(client, fake_users, monkeypatch):
    fake_users.add("demo", "x")

    async def delete(user_id, ticket_id):
        return ticket_id == 1

    monkeypatch.setattr(trajectes_repo, "delete_ticket", delete)
    assert client.delete("/tickets/1").status_code == 204
    assert client.delete("/tickets/99").status_code == 404
