# Tests del recol·lector (docker compose exec ingest pytest tests/test_collector.py)
#
# Es construeixen feeds de Renfe falsos amb el mateix format que els de debò (protobuf).

from google.transit import gtfs_realtime_pb2 as gtfs

from collector import (
    alert_events,
    build_trains,
    finished_event,
    replace_seen,
    route_of_alert,
    route_of_trip,
    train_events,
)


def trip_updates(*items):
    """items: (trip_id, delay, stop_id, cancel·lat)"""
    feed = gtfs.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = 1796238986
    for trip_id, delay, stop_id, cancelled in items:
        update = feed.entity.add(id=f"TU_{trip_id}").trip_update
        update.trip.trip_id = trip_id
        if cancelled:
            update.trip.schedule_relationship = gtfs.TripDescriptor.CANCELED
            continue
        update.delay = delay
        stu = update.stop_time_update.add(stop_id=stop_id)
        stu.arrival.delay = delay
    return feed


def positions(*items):
    """items: (trip_id, lat, lon, stop_id, current_status)"""
    feed = gtfs.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    for trip_id, lat, lon, stop_id, status in items:
        vehicle = feed.entity.add(id=f"VP_{trip_id}").vehicle
        vehicle.trip.trip_id = trip_id
        if lat is not None:
            vehicle.position.latitude = lat
            vehicle.position.longitude = lon
        vehicle.stop_id = stop_id
        vehicle.current_status = getattr(gtfs.VehiclePosition, status)
        vehicle.timestamp = 1796238981
    return feed


def test_routes_from_renfe_ids():
    assert route_of_trip("5135X25601R1") == "R1"
    assert route_of_trip("5136J15854R11") == "R11"   # horari nou: la versió canvia de 35X a 36J
    assert route_of_trip("5136J28280R2S") == "R2S"
    assert route_of_trip("5135X33518RL4") == "RL4"
    assert route_of_trip("5135X12345R2N") == "R2N"
    assert route_of_alert("51T0185R4") == "R4"
    assert route_of_alert("10T0011C4") == "C4"


def test_only_rodalies_and_both_feeds_joined():
    trains = build_trains(
        trip_updates(("5135X33529R4", 540, "78506", False), ("3035X23569C1", 0, "50703", False)),
        positions(("5135X33529R4", 41.72026, 1.826487, "78600", "STOPPED_AT")),
    )
    assert list(trains) == ["5135X33529R4"]  # el de Sevilla (3035X) no hi és
    train = trains["5135X33529R4"]
    assert (train.delay_s, train.stop_id, train.lat, train.lon) == (540, "78506", 41.72026, 1.82649)
    assert train.route == "R4"


def test_next_stop_is_the_one_of_the_delay():
    """Renfe posa a la posició l'última estació per on ha passat; la del retard és la següent."""
    trains = build_trains(
        trip_updates(("5136J1R1", 0, "79412", False), ("5136J2R1", 0, "71801", False)),
        positions(("5136J1R1", 41.4, 2.2, "79500", "IN_TRANSIT_TO"),
                  ("5136J2R1", 41.4, 2.2, "72305", "STOPPED_AT"),
                  ("5136J3R1", 41.4, 2.2, "72400", "INCOMING_AT")),
    )
    assert trains["5136J1R1"].next_stop_id == "79412"  # ha sortit de 79500 i va cap a 79412
    assert trains["5136J2R1"].next_stop_id == "71801"  # aturat a 72305: la propera és 71801
    assert trains["5136J3R1"].next_stop_id == "72400"  # sense retard: la de la posició


def test_events_follow_the_contract():
    trains = build_trains(
        trip_updates(("5135X33529R4", 540, "78506", False)),
        positions(("5135X33529R4", 41.72, 1.82, "78600", "STOPPED_AT")),
    )
    update, position = train_events(trains["5135X33529R4"], 1796238986)
    assert update == {"type": "trip_update", "trip_id": "5135X33529R4", "route": "R4", "status": "en_curs",
                      "ts": "2026-12-02T19:16:26Z", "delay_s": "540", "stop_id": "78506", "next_stop_id": "78506"}
    assert position["type"] == "vehicle_position"
    assert (position["lat"], position["lon"], position["current_status"]) == ("41.72", "1.82", "STOPPED_AT")
    assert all(value != "" for value in update.values())


def test_cancelled_train_has_no_delay_nor_position():
    trains = build_trains(
        trip_updates(("5135X9R11", 0, "", True)),
        positions(("5135X9R11", 41.9, 2.8, "79300", "STOPPED_AT")),
    )
    events = train_events(trains["5135X9R11"], 1796238986)
    assert [e["type"] for e in events] == ["trip_update"]
    assert events[0]["status"] == "cancellat" and "delay_s" not in events[0]


def test_train_without_position_only_sends_the_delay():
    trains = build_trains(trip_updates(("5135X1R1", 60, "79412", False)),
                          positions(("5135X1R1", None, None, "00000", "INCOMING_AT")))
    events = train_events(trains["5135X1R1"], 1796238986)
    assert [e["type"] for e in events] == ["trip_update"]
    assert events[0]["next_stop_id"] == "79412"  # "00000" no és cap parada


def test_alerts_in_catalan_one_event_per_line():
    feed = gtfs.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    alert = feed.entity.add(id="AVISO_1").alert
    alert.active_period.add(start=1796236080)
    for route_id in ("51T0185R4", "51T0212R4", "51T0030R7", "10T0011C4"):
        alert.informed_entity.add(route_id=route_id)
    alert.description_text.translation.add(text="Circulación restablecida", language="es")
    alert.description_text.translation.add(text="Circulació  restablerta", language="es")

    [(alert_id, events)] = alert_events(feed)
    assert alert_id == "AVISO_1"
    assert [e["route"] for e in events] == ["R4", "R7"]  # sense repetir R4 i sense la C4 de Madrid
    assert events[0]["text"] == "Circulació restablerta"
    assert events[0]["trip_id"] == ""


def test_finished_event():
    assert finished_event("5135X1R1", 1796238986) == {
        "type": "trip_update", "trip_id": "5135X1R1", "route": "R1", "status": "finalitzat", "ts": "2026-12-02T19:16:26Z"}


class FakePipeline:
    """Prou per a replace_seen: guarda les ordres i les aplica en fer execute()."""

    def __init__(self, sets):
        self.sets, self.ops = sets, []

    def __getattr__(self, name):
        return lambda *args: self.ops.append((name, args))

    def execute(self):
        results = []
        for name, args in self.ops:
            if name == "delete":
                results.append(int(self.sets.pop(args[0], None) is not None))
            elif name == "sadd":
                self.sets.setdefault(args[0], set()).update(args[1:])
                results.append(len(args) - 1)
            elif name == "sdiff":
                results.append(self.sets.get(args[0], set()) - self.sets.get(args[1], set()))
            elif name == "rename":
                self.sets[args[1]] = self.sets.pop(args[0])
                results.append(True)
        return results


class FakeRedis:
    def __init__(self):
        self.sets = {}

    def pipeline(self, transaction=True):
        return FakePipeline(self.sets)


def test_replace_seen_finds_the_trains_that_left():
    r = FakeRedis()
    assert replace_seen(r, {"A", "B"}) == set()      # la primera volta no acaba ningú
    assert replace_seen(r, {"B", "C"}) == {"A"}      # A ja no hi és: ha acabat
    assert r.sets["trains:seen"] == {"B", "C"}
    assert replace_seen(r, set()) == {"B", "C"}      # de nit no en queda cap
    assert "trains:seen" not in r.sets


def test_a_new_timetable_version_is_still_rodalies():
    """Renfe canvia "5135X" per "5136J" quan publica horari nou: han de continuar entrant."""
    trains = build_trains(
        trip_updates(("5136J15854R11", 300, "79300", False), ("1036J12345C5", 0, "18000", False)),
        positions(("5136J15854R11", 41.9794, 2.8170, "79300", "STOPPED_AT")),
    )
    assert list(trains) == ["5136J15854R11"]
    assert trains["5136J15854R11"].route == "R11"


# --- Trens que desapareixen del feed abans d'arribar --------------------------------------

from datetime import date, datetime, timedelta  # noqa: E402

from collector import MADRID, finished_trains, has_ended, scheduled_end  # noqa: E402

NOW = datetime(2026, 12, 3, 19, 40, tzinfo=MADRID)


def test_scheduled_end_after_midnight():
    assert scheduled_end(date(2026, 12, 3), 24 * 3600 + 15 * 60) == datetime(2026, 12, 4, 0, 15, tzinfo=MADRID)


def test_a_train_that_vanishes_half_an_hour_early_has_not_ended():
    """El cas real: un R11 Sils -> Girona desapareix a les 19:37 i havia d'arribar a les 20:07 (+3)."""
    end = datetime(2026, 12, 3, 20, 7, tzinfo=MADRID)
    assert not has_ended(end, 180, NOW)
    assert has_ended(end, 180, NOW + timedelta(minutes=22))   # 20:02: a 8 min del final, prou
    assert has_ended(None, None, NOW)                          # no és a l'horari: com sempre


class FakeSchedule:
    def __init__(self, ends):
        self.ends_by_trip, self.conn = ends, None

    def ends(self, trip_ids):
        return {t: e for t, e in self.ends_by_trip.items() if t in trip_ids}


class FakeHashes:
    def __init__(self, delays):
        self.delays = delays

    def hget(self, key, field):
        return self.delays.get(key.removeprefix("train:"))


def test_finished_trains_only_the_ones_whose_time_has_come():
    schedule = FakeSchedule({
        "EARLY": datetime(2026, 12, 3, 20, 7, tzinfo=MADRID),   # desaparegut 27 min abans
        "DONE": datetime(2026, 12, 3, 19, 35, tzinfo=MADRID),   # ja havia d'haver arribat
        "LATE": datetime(2026, 12, 3, 19, 35, tzinfo=MADRID),   # però porta +20 min
    })
    r = FakeHashes({"EARLY": "180", "LATE": "1200"})
    assert finished_trains(r, {"EARLY", "DONE", "LATE", "UNKNOWN"}, schedule, NOW) == {"DONE", "UNKNOWN"}
