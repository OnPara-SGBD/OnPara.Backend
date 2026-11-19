"""Bloc 4: dades que entren i surten dels endpoints d'usuaris."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class RegisterIn(BaseModel):
    # Lletres sense accents, números, punt, guió i guió baix. És l'àlies públic (RNF-12).
    username: str = Field(min_length=3, max_length=30, pattern=r"^[A-Za-z0-9_.-]+$", examples=["jordi"])
    password: str = Field(min_length=8, max_length=128, examples=["onpara123"])


class LoginIn(BaseModel):
    # Sense regles de format: si no coincideix, simplement és incorrecte (401)
    username: str = Field(min_length=1, max_length=30, examples=["demo"])
    password: str = Field(min_length=1, max_length=128, examples=["onpara123"])


class UserOut(BaseModel):
    id: int
    username: str
    role: Literal["viatger", "admin"]


class SessionOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserOut


class ReputationOut(BaseModel):
    value: float = Field(ge=0, le=1, examples=[0.82])
    hits: int = Field(description="Reports comprovats que eren certs")
    evaluated: int = Field(description="Reports ja comprovats")
    trusted: bool = Field(description='Etiqueta "Viatger fiable" (RF-27)')
    level: Literal["nou", "poc_fiable", "mitja", "fiable", "molt_fiable"]
    next_level: Literal["fiable", "molt_fiable"] | None = Field(description="Nivell següent, si n'hi ha")
    hits_to_next: int | None = Field(description="Encerts seguits que falten per arribar al nivell següent")


class RankOut(BaseModel):
    position: int = Field(description="1 = el viatger amb més reputació", examples=[2])
    total: int = Field(examples=[7])


class StatsOut(BaseModel):
    reports: int
    hits: int
    gps_verified: int


class MovementOut(BaseModel):
    delta: int = Field(examples=[1])
    reason: str = Field(examples=["Renfe ha confirmat el teu retard"])
    day: date
    route: str | None = Field(examples=["R11"])
    departure: str | None = Field(examples=["08:05"])


class ProfileOut(BaseModel):
    user: UserOut
    main_route: str | None = Field(description="Línia on viatja més", examples=["R11"])
    reputation: ReputationOut
    rank: RankOut | None = Field(description="Posició al rànquing de rep:ranking (Redis)")
    stats: StatsOut
    movements: list[MovementOut]


# --- Estadístiques de puntualitat (RF-38) ---

class DayDelayOut(BaseModel):
    day: date
    max_delay_min: int | None = Field(description="Retard màxim d'aquell dia; null si no hi ha dades")


class WeekdaySummaryOut(BaseModel):
    weekday: int = Field(ge=0, le=6, description="0 = dilluns ... 6 = diumenge")
    days_with_data: int
    late_ratio: float | None = Field(description="Proporció de dies amb retard >= late_threshold_min (0 a 1)")
    avg_delay_min: float | None


class TrainStatsOut(BaseModel):
    trip_id: str
    weekday: int = Field(ge=0, le=6)
    late_threshold_min: int = Field(description="A partir d'aquests minuts, el tren arriba tard")
    days: list[DayDelayOut] = Field(description="Els últims dies d'aquest dia de la setmana, del més antic al més nou")
    summary: WeekdaySummaryOut
    by_weekday: list[WeekdaySummaryOut]
