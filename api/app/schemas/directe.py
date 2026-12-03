"""Bloc 1 · Renfe en directe i mapa: models de sortida de l'API.

Els camps segueixen train:{trip_id} de db/redis/KEYS.md. El frontend en genera els tipus amb `npm run gen:api`.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

TrainStatus = Literal["programat", "en_curs", "cancellat", "finalitzat"]


class TrainOut(BaseModel):
    """L'estat en directe d'un tren, tal com és al Hash train:{trip_id}."""

    trip_id: str
    route: str | None = None
    headsign: str | None = Field(default=None, description="Destinació del tren (trips.headsign de l'horari)")
    route_color: str | None = Field(default=None, description="Color oficial de la línia, amb #")
    status: TrainStatus | None = None
    delay_s: int | None = Field(default=None, description="Retard oficial en segons; negatiu si va avançat (RF-11)")
    departure_at: datetime | None = Field(
        default=None,
        description="Quan surt de la primera parada (horari + retard). Si és més tard que ara, el tren encara "
        "espera a l'origen: Renfe ja el posa al mapa fins a una hora abans de sortir",
    )
    next_stop_id: str | None = None
    next_stop_name: str | None = None
    lat: float | None = None
    lon: float | None = None
    heading: int | None = Field(default=None, description="Cap on va el tren, en graus (0 = nord, 90 = est)")
    stop_status: Literal["aturat", "arribant", "en_cami"] | None = Field(
        default=None, description="Aturat a la propera parada, arribant-hi o en camí (Renfe)")
    updated_at: str | None = Field(default=None, description="Quan va arribar la dada de Renfe (ISO 8601, UTC)")
    age_s: int | None = Field(default=None, description="Fa quants segons de la dada (RF-15: \"fa 20 s\")")


class MapLineOut(BaseModel):
    """Una línia de Rodalies per dibuixar-la al mapa (RF-30)."""

    route: str = Field(description="R1, R11...")
    color: str = Field(description="Color oficial, amb #")
    text_color: str
    name: str | None = None
    paths: list[list[tuple[float, float]]] = Field(description="Recorreguts simplificats, punts [lat, lon]")


class MapStationOut(BaseModel):
    """Una estació al mapa (de l'índex idx:stations de Redis Search)."""

    stop_id: str
    name: str
    lat: float
    lon: float
    lines: list[str] = Field(description="Línies que hi paren: R11, R2N...")


class ArrivalOut(BaseModel):
    """Un tren que passarà aviat per una estació."""

    trip_id: str
    route: str
    route_color: str | None = Field(default=None, description="Color oficial de la línia, amb #")
    headsign: str | None = Field(default=None, description="Destinació del tren")
    origin: str | None = Field(default=None, description="D'on surt el tren")
    scheduled: str = Field(description="Hora de l'horari a aquesta estació, HH:MM")
    expected: str | None = Field(default=None, description="Hora prevista amb el retard de Renfe, HH:MM")
    delay_s: int | None = None
    minutes: int = Field(description="Minuts que falten (0 = arriba ara)")
    status: TrainStatus | None = Field(default=None, description="Sense valor: Renfe encara no en parla (no ha sortit)")
    ends_here: bool = Field(description="El tren acaba el recorregut en aquesta estació")


class StationArrivalsOut(BaseModel):
    stop_id: str
    name: str
    lines: list[str]
    arrivals: list[ArrivalOut]


class PathStopOut(BaseModel):
    stop_id: str
    name: str
    lat: float
    lon: float
    scheduled: str
    expected: str | None = None
    passed: bool
    is_next: bool


class TrainPathOut(BaseModel):
    """El trajecte sencer d'un tren: el traçat de la via i les parades, amb les que ja ha fet."""

    trip_id: str
    route: str
    route_color: str | None = None
    headsign: str | None = None
    status: TrainStatus | None = None
    delay_s: int | None = None
    shape: list[tuple[float, float]] = Field(description="Traçat de la via, punts [lat, lon]")
    stops: list[PathStopOut]
