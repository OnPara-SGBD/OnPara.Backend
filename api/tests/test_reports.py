# Tests dels endpoints de reports (docker compose exec api pytest)

from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.main import app
from app.repositories import pg_repo, redis_repo, reports_repo

DEMO_USER = CurrentUser(id=1, username="demo", role="viatger")


async def _noop() -> None:
    return None


async def _fake_user() -> CurrentUser:
    return DEMO_USER


async def _running_train(trip_id, today, live=None):
    """Per defecte, el tren circula ara (les proves de quan no es pot són a test_boarding.py)."""
    return reports_repo.TripSchedule(0, 48 * 3600, True, True), {"status": "en_curs"}


def _client(monkeypatch) -> TestClient:
    monkeypatch.setattr(pg_repo, "open_pool", _noop)
    monkeypatch.setattr(pg_repo, "close_pool", _noop)
    monkeypatch.setattr(redis_repo, "close", _noop)
    monkeypatch.setattr(reports_repo, "get_boarding_info", _running_train)
    app.dependency_overrides[current_user] = _fake_user
    return TestClient(app)


def test_checkin_publishes_when_new(monkeypatch):
    published: list[tuple[str, dict]] = []

    async def fake_add_checkin(user_id, trip_id, service_date, gps_verified=False):
        return False, 4, gps_verified

    async def fake_publish(trip_id, event):
        published.append((trip_id, event))

    monkeypatch.setattr(reports_repo, "add_checkin", fake_add_checkin)
    monkeypatch.setattr(reports_repo, "publish_trip_event", fake_publish)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/trips/demo-R11-0805/checkin")
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    assert res.json() == {"trip_id": "demo-R11-0805", "riders": 4, "already": False, "gps_verified": False}
    assert published == [("demo-R11-0805", {"type": "riders", "trip_id": "demo-R11-0805", "riders": 4})]


def test_checkin_with_gps_near_train_verifies(monkeypatch):
    async def fake_near(trip_id, lat, lon):
        return True

    async def fake_add_checkin(user_id, trip_id, service_date, gps_verified=False):
        return True, 4, gps_verified

    monkeypatch.setattr(reports_repo, "is_near_train", fake_near)
    monkeypatch.setattr(reports_repo, "add_checkin", fake_add_checkin)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/trips/demo-R11-0805/checkin", json={"lat": 41.865, "lon": 2.812})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    assert res.json() == {"trip_id": "demo-R11-0805", "riders": 4, "already": True, "gps_verified": True}


def test_checkin_with_gps_far_not_verified(monkeypatch):
    async def fake_far(trip_id, lat, lon):
        return False

    async def fake_add_checkin(user_id, trip_id, service_date, gps_verified=False):
        return False, 4, gps_verified

    async def fake_publish(trip_id, event):
        return None

    monkeypatch.setattr(reports_repo, "is_near_train", fake_far)
    monkeypatch.setattr(reports_repo, "add_checkin", fake_add_checkin)
    monkeypatch.setattr(reports_repo, "publish_trip_event", fake_publish)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/trips/demo-R11-0805/checkin", json={"lat": 41.0, "lon": 2.0})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    assert res.json()["gps_verified"] is False


def test_create_report_ok(monkeypatch):
    published: list[dict] = []

    async def fake_allow(user_id, max_reports):
        return True

    async def fake_verified(user_id, trip_id, service_date):
        return False

    async def fake_create(**kwargs):
        return {
            "report_id": "12",
            "trip_id": kwargs["trip_id"],
            "user_id": str(kwargs["user_id"]),
            "alias": kwargs["alias"],
            "category": kwargs["category"],
            "observed_delay_min": "8",
            "comment": kwargs["comment"] or "",
            "gps_verified": "1" if kwargs["gps_verified"] else "0",
            "status": "per_confirmar",
            "confirmations": "0",
            "denials": "0",
            "created_at": "2026-11-19T08:10:00Z",
        }

    async def fake_publish(trip_id, event):
        published.append(event)

    monkeypatch.setattr(reports_repo, "check_rate_limit", fake_allow)
    monkeypatch.setattr(reports_repo, "has_verified_checkin", fake_verified)
    monkeypatch.setattr(reports_repo, "create_report", fake_create)
    monkeypatch.setattr(reports_repo, "publish_trip_event", fake_publish)

    try:
        with _client(monkeypatch) as client:
            res = client.post(
                "/reports",
                json={"trip_id": "demo-R11-0805", "category": "retard", "observed_delay_min": 8, "comment": "Aturat a Sils"},
            )
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 201
    body = res.json()
    assert body["report_id"] == 12
    assert body["alias"] == "demo"
    assert body["status"] == "per_confirmar"
    assert body["gps_verified"] is False
    assert published and published[0]["type"] == "report"


def test_create_report_inherits_verified_checkin(monkeypatch):
    async def fake_allow(user_id, max_reports):
        return True

    async def fake_verified(user_id, trip_id, service_date):
        return True

    async def fake_create(**kwargs):
        return {
            "report_id": "15",
            "trip_id": kwargs["trip_id"],
            "user_id": str(kwargs["user_id"]),
            "alias": kwargs["alias"],
            "category": kwargs["category"],
            "gps_verified": "1" if kwargs["gps_verified"] else "0",
            "status": "per_confirmar",
            "confirmations": "0",
            "denials": "0",
            "created_at": "2026-11-21T09:00:00Z",
        }

    async def fake_publish(trip_id, event):
        return None

    monkeypatch.setattr(reports_repo, "check_rate_limit", fake_allow)
    monkeypatch.setattr(reports_repo, "has_verified_checkin", fake_verified)
    monkeypatch.setattr(reports_repo, "create_report", fake_create)
    monkeypatch.setattr(reports_repo, "publish_trip_event", fake_publish)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/reports", json={"trip_id": "demo-R11-0805", "category": "ple"})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 201
    assert res.json()["gps_verified"] is True


def test_create_report_verifies_gps_from_coords(monkeypatch):
    async def fake_allow(user_id, max_reports):
        return True

    async def fake_verified(user_id, trip_id, service_date):
        return False

    async def fake_near(trip_id, lat, lon):
        return True

    async def fake_create(**kwargs):
        return {
            "report_id": "16",
            "trip_id": kwargs["trip_id"],
            "user_id": str(kwargs["user_id"]),
            "alias": kwargs["alias"],
            "category": kwargs["category"],
            "gps_verified": "1" if kwargs["gps_verified"] else "0",
            "status": "per_confirmar",
            "confirmations": "0",
            "denials": "0",
            "created_at": "2026-11-21T09:00:00Z",
        }

    async def fake_publish(trip_id, event):
        return None

    monkeypatch.setattr(reports_repo, "check_rate_limit", fake_allow)
    monkeypatch.setattr(reports_repo, "has_verified_checkin", fake_verified)
    monkeypatch.setattr(reports_repo, "is_near_train", fake_near)
    monkeypatch.setattr(reports_repo, "create_report", fake_create)
    monkeypatch.setattr(reports_repo, "publish_trip_event", fake_publish)

    try:
        with _client(monkeypatch) as client:
            res = client.post(
                "/reports",
                json={"trip_id": "demo-R11-0805", "category": "ple", "lat": 41.865, "lon": 2.812},
            )
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 201
    assert res.json()["gps_verified"] is True


def test_create_report_rate_limited(monkeypatch):
    async def fake_block(user_id, max_reports):
        return False

    monkeypatch.setattr(reports_repo, "check_rate_limit", fake_block)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/reports", json={"trip_id": "demo-R11-0805", "category": "ple"})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 429


def test_create_report_rejects_invalid_payload(monkeypatch):
    try:
        with _client(monkeypatch) as client:
            res = client.post(
                "/reports",
                json={"trip_id": "demo-R11-0805", "category": "ple", "comment": "a" * 141},
            )
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 422


def test_vote_own_report_rejected(monkeypatch):
    async def fake_meta(report_id):
        return ("demo-R11-0805", DEMO_USER.id, "per_confirmar")

    monkeypatch.setattr(reports_repo, "get_report_meta", fake_meta)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/reports/12/vote", json={"vote": 1})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 400


def test_vote_eliminated_report_returns_404(monkeypatch):
    async def fake_meta(report_id):
        return ("demo-R11-0805", 99, "eliminat")

    monkeypatch.setattr(reports_repo, "get_report_meta", fake_meta)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/reports/12/vote", json={"vote": 1})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 404


def test_vote_other_report_ok(monkeypatch):
    published: list[dict] = []

    async def fake_meta(report_id):
        return ("demo-R11-0805", 99, "per_confirmar")

    async def fake_upsert(report_id, user_id, vote):
        return 2, 0, "per_confirmar"

    async def fake_publish(trip_id, event):
        published.append(event)

    monkeypatch.setattr(reports_repo, "get_report_meta", fake_meta)
    monkeypatch.setattr(reports_repo, "upsert_vote", fake_upsert)
    monkeypatch.setattr(reports_repo, "publish_trip_event", fake_publish)

    try:
        with _client(monkeypatch) as client:
            res = client.post("/reports/12/vote", json={"vote": 1})
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    assert res.json() == {
        "report_id": 12,
        "confirmations": 2,
        "denials": 0,
        "status": "per_confirmar",
        "my_vote": 1,
    }
    assert published and published[0]["type"] == "vots"


def test_train_stops_applies_delay(monkeypatch):
    async def fake_stops(trip_id):
        return (
            ("R11", "Barcelona-Sants"),
            [
                (1, "demo-girona", "Girona", 8 * 3600 + 5 * 60),
                (2, "demo-caldes", "Caldes de Malavella", 8 * 3600 + 19 * 60),
            ],
        )

    async def fake_live(trip_id):
        return {
            "status": "en_curs",
            "delay_s": "420",
            "next_stop_id": "demo-caldes",
            "next_stop_name": "Caldes de Malavella",
            "updated_at": "2026-11-19T08:10:00Z",
        }

    async def fake_riders(trip_id, user_id):
        return 3, True

    async def fake_verified(user_id, trip_id, service_date):
        return True

    monkeypatch.setattr(reports_repo, "get_trip_stops", fake_stops)
    monkeypatch.setattr(reports_repo, "get_train_live", fake_live)
    monkeypatch.setattr(reports_repo, "riders_info", fake_riders)
    monkeypatch.setattr(reports_repo, "has_verified_checkin", fake_verified)

    try:
        with _client(monkeypatch) as client:
            res = client.get("/trains/demo-R11-0805/stops")
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    data = res.json()
    assert data["riders"] == 3
    assert data["checked_in"] is True
    assert data["gps_verified"] is True
    assert data["stops"][0]["scheduled"] == "08:05"
    assert data["stops"][0]["expected"] == "08:12"
    assert data["stops"][0]["passed"] is True
    assert data["stops"][1]["is_next"] is True
