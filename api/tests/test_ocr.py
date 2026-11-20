"""Bloc 2 · Escanejar un bitllet (RF-08): què es llegeix del text que dona Tesseract.

Tesseract no s'executa aquí: es prova la part que decideix l'origen, la destinació,
el dia i l'hora a partir del text, i l'endpoint amb l'OCR substituït.
"""

from datetime import date, time

import pytest

from app.repositories import trajectes_repo
from app.services import ocr

STATIONS = [
    ("79300", "Girona"),
    ("71801", "Barcelona-Sants"),
    ("71802", "Barcelona-Passeig de Gràcia"),
    ("79600", "Arenys de Mar"),
    ("79400", "Caldes de Malavella"),
    ("78805", "Sants"),  # un nom curt que és dins d'un altre de més llarg
]


def test_ticket_with_labels():
    text = """RENFE  RODALIES DE CATALUNYA
    ORIGEN: GIRONA
    DESTÍ: BARCELONA-SANTS
    DATA 21/11/2026   SORTIDA 08:05
    PREU 9,25 €"""
    scan = ocr.parse_ticket(text, STATIONS)
    assert scan.origin == ("79300", "Girona")
    assert scan.destination == ("71801", "Barcelona-Sants")
    assert scan.day == date(2026, 11, 21)
    assert scan.departure == time(8, 5)


def test_labels_win_over_the_order_of_the_text():
    text = "DESTINO\nBARCELONA SANTS\nORIGEN\nGIRONA"
    scan = ocr.parse_ticket(text, STATIONS)
    assert scan.origin == ("79300", "Girona")
    assert scan.destination == ("71801", "Barcelona-Sants")


def test_both_stations_on_the_same_line_and_ocr_mistakes():
    # Errors típics de l'OCR: l en lloc de I, 5 en lloc de S
    scan = ocr.parse_ticket("GlRONA > BARCELONA-SANT5\n20.11.26 18:35", STATIONS)
    assert scan.origin == ("79300", "Girona")
    assert scan.destination == ("71801", "Barcelona-Sants")
    assert scan.day == date(2026, 11, 20)
    assert scan.departure == time(18, 35)  # la data "20.11.26" no es confon amb una hora


def test_station_names_with_de_are_not_taken_as_labels():
    scan = ocr.parse_ticket("CALDES DE MALAVELLA\nARENYS DE MAR", STATIONS)
    assert scan.origin == ("79400", "Caldes de Malavella")
    assert scan.destination == ("79600", "Arenys de Mar")


def test_the_longest_name_wins():
    scan = ocr.parse_ticket("De: Girona  A: Barcelona Sants", STATIONS)
    assert scan.destination == ("71801", "Barcelona-Sants")


def test_text_without_stations():
    scan = ocr.parse_ticket("TIQUET DE COMPRA\nGRÀCIES", STATIONS)
    assert scan.origin is None and scan.destination is None
    assert scan.day is None and scan.departure is None


def test_impossible_dates_are_ignored():
    assert ocr.find_date("31/02/2026") is None
    assert ocr.find_date("05/12/26") == date(2026, 12, 5)


# --- Endpoint ------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def scans_allowed(monkeypatch):
    """Per defecte, l'usuari encara no ha arribat al límit d'escanejos."""
    counted = []

    async def count(user_id, window_s):
        counted.append(window_s)
        return len(counted)

    monkeypatch.setattr(trajectes_repo, "count_scan", count)
    return counted


@pytest.fixture
def fake_ocr(monkeypatch):
    async def stations():
        return STATIONS

    monkeypatch.setattr(trajectes_repo, "all_stations", stations)
    monkeypatch.setattr(ocr, "read_image", lambda data: "ORIGEN GIRONA\nDESTÍ BARCELONA-SANTS\n21/11/2026 08:05")


def test_scan_endpoint(client, fake_ocr, fake_users):
    fake_users.add("demo", "x")
    response = client.post("/tickets/scan", files={"photo": ("bitllet.jpg", b"jpeg", "image/jpeg")})
    assert response.status_code == 200
    assert response.json() == {
        "origin": {"stop_id": "79300", "name": "Girona"},
        "destination": {"stop_id": "71801", "name": "Barcelona-Sants"},
        "service_date": "2026-11-21",
        "departure": "08:05",
    }


def test_scan_rejects_files_that_are_not_photos(client, fake_users, monkeypatch):
    fake_users.add("demo", "x")

    def unreadable(data):
        raise ocr.UnreadableImage

    monkeypatch.setattr(ocr, "read_image", unreadable)
    response = client.post("/tickets/scan", files={"photo": ("a.txt", b"hola", "text/plain")})
    assert response.status_code == 415


def test_scan_rejects_huge_photos(client, fake_users, monkeypatch):
    fake_users.add("demo", "x")
    monkeypatch.setattr(ocr, "MAX_IMAGE_BYTES", 10)
    response = client.post("/tickets/scan", files={"photo": ("b.jpg", b"x" * 11, "image/jpeg")})
    assert response.status_code == 413


def test_read_image_rejects_a_text_file():
    pytest.importorskip("PIL")
    with pytest.raises(ocr.UnreadableImage):
        ocr.read_image(b"no soc una foto")


def test_scan_limit_per_hour(client, fake_ocr, fake_users, monkeypatch):
    fake_users.add("demo", "x")

    async def eleventh(user_id, window_s):
        assert window_s == 3600
        return 11

    monkeypatch.setattr(trajectes_repo, "count_scan", eleventh)
    response = client.post("/tickets/scan", files={"photo": ("b.jpg", b"jpeg", "image/jpeg")})
    assert response.status_code == 429
