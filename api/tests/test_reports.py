"""Proves del Bloc 3 (Reports i temps real) sense necessitat de Redis ni PostgreSQL.

Executa-les amb:  docker compose exec api pytest
"""

from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.main import app
from app.repositories import pg_repo, redis_repo, reports_repo

DEMO_USER = CurrentUser(id=1, username="demo", role="viatger")


async def _noop() -> None:
    return None


async def _fake_user() -> CurrentUser:
    return DEMO_USER


def _client(monkeypatch) -> TestClient:
    monkeypatch.setattr(pg_repo, "open_pool", _noop)
    monkeypatch.setattr(pg_repo, "close_pool", _noop)
    monkeypatch.setattr(redis_repo, "close", _noop)
    app.dependency_overrides[current_user] = _fake_user
    return TestClient(app)


def test_checkin_publishes_when_new(monkeypatch):
    published: list[tuple[str, dict]] = []

    async def fake_add_checkin(user_id, trip_id, service_date):
        return False, 4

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
    assert res.json() == {"trip_id": "demo-R11-0805", "riders": 4, "already": False}
    assert published == [("demo-R11-0805", {"type": "riders", "trip_id": "demo-R11-0805", "riders": 4})]


def test_create_report_ok(monkeypatch):
    published: list[dict] = []

    async def fake_allow(user_id, max_reports):
        return True

    async def fake_create(**kwargs):
        return {
            "report_id": "12",
            "trip_id": kwargs["trip_id"],
            "user_id": str(kwargs["user_id"]),
            "alias": kwargs["alias"],
            "category": kwargs["category"],
            "observed_delay_min": "8",
            "comment": kwargs["comment"] or "",
            "gps_verified": "0",
            "status": "per_confirmar",
            "confirmations": "0",
            "denials": "0",
            "created_at": "2026-11-19T08:10:00Z",
        }

    async def fake_publish(trip_id, event):
        published.append(event)

    monkeypatch.setattr(reports_repo, "check_rate_limit", fake_allow)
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
    assert published and published[0]["type"] == "report"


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
        return 3, False

    monkeypatch.setattr(reports_repo, "get_trip_stops", fake_stops)
    monkeypatch.setattr(reports_repo, "get_train_live", fake_live)
    monkeypatch.setattr(reports_repo, "riders_info", fake_riders)

    try:
        with _client(monkeypatch) as client:
            res = client.get("/trains/demo-R11-0805/stops")
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    data = res.json()
    assert data["riders"] == 3
    assert data["stops"][0]["scheduled"] == "08:05"
    assert data["stops"][0]["expected"] == "08:12"
    assert data["stops"][0]["passed"] is True
    assert data["stops"][1]["is_next"] is True
