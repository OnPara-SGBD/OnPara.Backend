"""Bloc 3 · Reports i temps real: models d'entrada i sortida de l'API.

Els camps segueixen db/redis/KEYS.md (incident:{report_id}) i db/postgres/init.sql (reports).
El frontend en genera els tipus amb `npm run gen:api`.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Mateixos valors que el CHECK de reports.category a init.sql (RF-18)
Category = Literal["puntual", "retard", "ple", "aturat", "sense_clima", "incidencia", "cancellat"]

# per_confirmar i fiable (RF-27); descartat i eliminat els posa el bloc 4
ReportStatus = Literal["per_confirmar", "fiable", "descartat", "eliminat"]


# --- Check-in (RF-16) --------------------------------------------------------


class CheckinOut(BaseModel):
    trip_id: str
    riders: int = Field(description="Viatgers a bord (SCARD de trip:{trip_id}:riders)")
    already: bool = Field(description="True si ja havies fet check-in avui en aquest tren")


# --- Reports (RF-18, RF-19, RF-21, RF-22) ------------------------------------


class ReportIn(BaseModel):
    """El que envia l'app. Tot el que no sigui això es rebutja amb un 422 (RNF-10)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    trip_id: str = Field(min_length=1, max_length=100)
    category: Category
    observed_delay_min: int | None = Field(default=None, ge=0, le=600)
    comment: str | None = Field(default=None, max_length=140)


class ReportOut(BaseModel):
    """Un report en directe, tal com és al Hash incident:{report_id}."""

    report_id: int
    trip_id: str
    user_id: int
    alias: str = Field(description="users.username, mai dades personals (RNF-12)")
    category: Category
    observed_delay_min: int | None = None
    comment: str | None = None
    gps_verified: bool
    status: ReportStatus
    confirmations: int
    denials: int
    created_at: str = Field(description="ISO 8601 en UTC")
    my_vote: Literal[1, -1] | None = Field(default=None, description="El meu vot en aquest report, si n'he fet")


# --- Vots (RF-20) ------------------------------------------------------------


class VoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vote: Literal[1, -1] = Field(description="1 = confirmo, -1 = desmenteixo")


class VoteOut(BaseModel):
    report_id: int
    confirmations: int
    denials: int
    status: ReportStatus
    my_vote: Literal[1, -1]


# --- Parades del tren (RF-11, RF-12, RF-13) ----------------------------------


class TrainLive(BaseModel):
    """Part de train:{trip_id} (bloc 1) que fa servir la pantalla 3."""

    status: str | None = None
    delay_s: int | None = None
    next_stop_name: str | None = None
    updated_at: str | None = None


class StopOut(BaseModel):
    stop_sequence: int
    stop_id: str
    name: str
    scheduled: str = Field(description="Hora programada HH:MM")
    expected: str | None = Field(default=None, description="Hora prevista HH:MM amb el retard en directe")
    passed: bool
    is_next: bool


class TrainStopsOut(BaseModel):
    trip_id: str
    route: str
    headsign: str | None = None
    live: TrainLive | None = None
    riders: int
    checked_in: bool
    stops: list[StopOut]
