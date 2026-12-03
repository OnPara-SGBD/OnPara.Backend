"""Bloc 1 · Renfe en directe i mapa: models de sortida de l'API.

Els camps segueixen train:{trip_id} de db/redis/KEYS.md. El frontend en genera els tipus amb `npm run gen:api`.
"""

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
