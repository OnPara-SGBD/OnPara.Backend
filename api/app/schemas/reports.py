from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal["puntual", "retard", "ple", "aturat", "sense_clima", "incidencia", "cancellat"]
ReportStatus = Literal["per_confirmar", "fiable", "descartat", "eliminat"]


class CheckinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class CheckinOut(BaseModel):
    trip_id: str
    riders: int
    already: bool
    gps_verified: bool


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    trip_id: str = Field(min_length=1, max_length=100)
    category: Category
    observed_delay_min: int | None = Field(default=None, ge=0, le=600)
    comment: str | None = Field(default=None, max_length=140)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)


class ReportOut(BaseModel):
    report_id: int
    trip_id: str
    user_id: int
    alias: str
    category: Category
    observed_delay_min: int | None = None
    comment: str | None = None
    gps_verified: bool
    status: ReportStatus
    confirmations: int
    denials: int
    created_at: str
    my_vote: Literal[1, -1] | None = None


class VoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vote: Literal[1, -1]


class VoteOut(BaseModel):
    report_id: int
    confirmations: int
    denials: int
    status: ReportStatus
    my_vote: Literal[1, -1]


class TrainLive(BaseModel):
    status: str | None = None
    delay_s: int | None = None
    next_stop_name: str | None = None
    updated_at: str | None = None


class StopOut(BaseModel):
    stop_sequence: int
    stop_id: str
    name: str
    scheduled: str
    expected: str | None = None
    passed: bool
    is_next: bool


class BoardingOut(BaseModel):
    """Si ara es pot dir "He pujat" i reportar en aquest tren, i si no, per què."""

    allowed: bool
    reason: str | None = Field(default=None, description="Per què no, en una frase per a l'usuari")
    opens_at: str | None = Field(default=None, description="HH:MM a partir de quan es podrà, si encara és d'hora")


class TrainStopsOut(BaseModel):
    trip_id: str
    route: str
    headsign: str | None = None
    live: TrainLive | None = None
    riders: int
    checked_in: bool
    gps_verified: bool
    boarding: BoardingOut
    stops: list[StopOut]
