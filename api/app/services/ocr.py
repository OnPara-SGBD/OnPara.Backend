"""Bloc 2 · Escanejar un bitllet amb la càmera (RF-08, RT-09).

1. read_image(): Tesseract llegeix el text de la foto (al servidor, dins del contenidor de l'API).
2. parse_ticket(): busca en aquest text l'origen, la destinació, el dia i l'hora.
   Les estacions es comparen amb les de l'horari de Renfe (taula stations), tolerant els
   errors típics de l'OCR ("GlRONA", "BARCELONA-SANT5").

L'OCR només omple el formulari d'Afegir bitllet: l'usuari ho revisa i tria el tren com sempre.
Afegir el bitllet a mà continua sent el camí principal (requeriments, secció de riscos).
"""

import io
import re
from dataclasses import dataclass
from datetime import date, time
from difflib import SequenceMatcher

from app.services.trajectes import normalize

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_SCANS = 10          # bitllets per usuari i hora
SCAN_WINDOW_S = 3600
# Paraules que diuen què ve després, en català, castellà i anglès
ORIGIN_WORDS = {"origen", "origin", "de", "des", "desde", "sortida", "salida", "from"}
DESTINATION_WORDS = {"desti", "destino", "destinacio", "destination", "a", "fins", "hasta", "arribada", "llegada", "to"}
MIN_SIMILARITY = 0.84


class UnreadableImage(Exception):
    """El fitxer no és una imatge que es pugui obrir."""


def read_image(data: bytes) -> str:
    """Text de la foto del bitllet. Fa servir Tesseract amb català i castellà."""
    import pytesseract
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)  # les fotos del mòbil sovint venen girades
    except (UnidentifiedImageError, OSError) as error:
        raise UnreadableImage from error
    image = ImageOps.autocontrast(ImageOps.grayscale(image))
    if image.width < 1400:  # Tesseract llegeix millor les lletres grans
        scale = 1400 / image.width
        image = image.resize((1400, round(image.height * scale)))
    return pytesseract.image_to_string(image, lang="cat+spa", config="--psm 6")


@dataclass(frozen=True)
class Found:
    stop_id: str
    name: str
    line: int      # a quina línia del text és
    column: int    # on comença dins la línia (per saber l'ordre)
    score: float


@dataclass(frozen=True)
class TicketScan:
    origin: tuple[str, str] | None        # (stop_id, nom)
    destination: tuple[str, str] | None
    day: date | None
    departure: time | None


# Lletres que l'OCR confon sovint. Es comparen per la forma: "glrona" i "girona" queden iguals
_SHAPES = str.maketrans({"l": "i", "1": "i", "0": "o", "5": "s", "8": "b"})


def _shape(text: str) -> str:
    return text.translate(_SHAPES)


def _best_in_line(words: list[str], station: str) -> tuple[float, int, int]:
    """El tros de la línia que més s'assembla al nom de l'estació: (semblança, on comença, quantes paraules)."""
    size = len(station.split())
    best = (0.0, -1, 0)
    for start in range(len(words)):
        for width in sorted({size - 1, size, size + 1} - {0}):
            if start + width > len(words):
                continue
            chunk = " ".join(words[start:start + width])
            ratio = SequenceMatcher(None, _shape(chunk), _shape(station)).ratio()
            if ratio > best[0]:
                best = (ratio, start, width)
    return best


def find_stations(lines: list[str], stations: list[tuple[str, str]]) -> list[Found]:
    """Estacions que surten al text, en ordre de lectura. N'hi pot haver dues a la mateixa línia
    ("GIRONA > BARCELONA SANTS"), però no dues al mateix tros de text."""
    normalized = [(stop_id, name, normalize(name)) for stop_id, name in stations]
    found = []
    for number, line in enumerate(lines):
        words = line.split()
        if not words:
            continue
        candidates = []
        for stop_id, name, station in normalized:
            score, start, width = _best_in_line(words, station)
            needed = 0.92 if len(station) <= 5 else MIN_SIMILARITY  # els noms curts, més estrictes
            if score >= needed:
                # A igual semblança guanya el nom més llarg ("Barcelona-Sants" millor que "Sants")
                candidates.append((score + len(station) / 1000, start, width, stop_id, name))
        used: set[int] = set()
        for score, start, width, stop_id, name in sorted(candidates, reverse=True):
            span = set(range(start, start + width))
            if span & used:
                continue
            used |= span
            found.append(Found(stop_id, name, number, start, score))
    return sorted(found, key=lambda f: (f.line, f.column))


def _labelled(lines: list[str], found: list[Found], keywords: set[str]) -> Found | None:
    """L'estació que porta una etiqueta al davant ("ORIGEN: GIRONA", "A: SANTS"),
    o a la línia de sobre si l'etiqueta hi va sola ("DESTÍ" i a sota el nom)."""
    for f in found:
        before = lines[f.line].split()[: f.column]
        if before and before[-1] in keywords:
            return f
        if f.column == 0 and f.line > 0:
            above = set(lines[f.line - 1].split())
            if above and above <= keywords:
                return f
    return None


DATE_RE = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\b")
TIME_RE = re.compile(r"\b([01]?\d|2[0-3])[:.h]([0-5]\d)\b")


def find_date(text: str) -> date | None:
    for d, m, y in DATE_RE.findall(text):
        year = int(y) + 2000 if len(y) == 2 else int(y)
        try:
            return date(year, int(m), int(d))
        except ValueError:
            continue
    return None


def find_time(text: str) -> time | None:
    # Les dates "20.11.26" no compten com a hora: es treuen abans de buscar
    for h, m in TIME_RE.findall(DATE_RE.sub(" ", text)):
        return time(int(h), int(m))
    return None


def parse_ticket(text: str, stations: list[tuple[str, str]]) -> TicketScan:
    lines = [normalize(line) for line in text.splitlines()]
    found = find_stations(lines, stations)

    origin = _labelled(lines, found, ORIGIN_WORDS)
    destination = _labelled(lines, [f for f in found if f != origin], DESTINATION_WORDS)
    # Sense etiquetes: la primera estació que surt és l'origen i la següent, la destinació
    rest = [f for f in found if f not in (origin, destination)]
    if origin is None and rest:
        origin = rest.pop(0)
    rest = [f for f in rest if origin is None or f.stop_id != origin.stop_id]
    if destination is None and rest:
        destination = rest.pop(0)

    return TicketScan(
        origin=(origin.stop_id, origin.name) if origin else None,
        destination=(destination.stop_id, destination.name) if destination else None,
        day=find_date(text),
        departure=find_time(text),
    )
