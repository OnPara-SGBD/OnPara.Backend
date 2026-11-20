"""Bloc 4: dades que entren i surten dels endpoints d'usuaris."""

from datetime import date, datetime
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


USERNAME_PATTERN = r"^[A-Za-z0-9_.-]+$"


class GoogleLoginIn(BaseModel):
    credential: str = Field(min_length=20, max_length=4096, description="ID token que dona Google a l'app")
    # Només la primera vegada: l'àlies que ha triat (si no n'hi ha, l'API en proposa un)
    username: str | None = Field(default=None, min_length=3, max_length=30, pattern=USERNAME_PATTERN)


class AuthProvidersOut(BaseModel):
    google_client_id: str | None = Field(description="Client ID per al botó de Google; null si no està configurat")
    demo: bool = Field(description="Si surt el botó de provar l'app amb el compte de demo")


class UserOut(BaseModel):
    id: int
    username: str
    role: Literal["viatger", "admin"]


class GoogleLoginOut(BaseModel):
    session: "SessionOut | None" = Field(description="La sessió, o null si ha de triar un àlies")
    needs_username: bool
    suggestion: str | None = Field(description="Àlies proposat a partir del correu (només si needs_username)")


class SessionOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserOut


Level = Literal["nou", "poc_fiable", "mitja", "fiable", "molt_fiable"]


class ReputationOut(BaseModel):
    value: float = Field(ge=0, le=1, examples=[0.82])
    hits: int = Field(description="Reports comprovats que eren certs")
    evaluated: int = Field(description="Reports ja comprovats")
    trusted: bool = Field(description='Etiqueta "Viatger fiable" (RF-27)')
    level: Level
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


# --- Rànquings (RF-29, RF-40) ---

class RankedUserOut(BaseModel):
    position: int = Field(examples=[1])
    user_id: int
    username: str = Field(examples=["jordi"])
    reputation: float = Field(ge=0, le=1, examples=[0.92])
    level: Level
    evaluated: int = Field(description="Reports comprovats")


class UserRankingOut(BaseModel):
    total: int = Field(description="Viatgers que hi ha al rànquing")
    top: list[RankedUserOut]
    me: RankedUserOut | None = Field(description="La meva posició (si he iniciat sessió)")


class LateTrainOut(BaseModel):
    trip_id: str
    route: str | None = Field(examples=["R11"])
    departure: str | None = Field(description="Hora de sortida", examples=["08:05"])
    origin: str | None = Field(examples=["Girona"])
    destination: str | None = Field(examples=["Barcelona-Sants"])
    days_with_data: int
    late_ratio: float = Field(ge=0, le=1, description="Proporció de dies que ha arribat tard")
    avg_delay_min: float
    max_delay_min: int


class TrainRankingOut(BaseModel):
    days: int = Field(description="Dies que es miren enrere")
    late_threshold_min: int
    trains: list[LateTrainOut] = Field(description="Del més impuntual al menys")


# --- Previsió de retard (RF-39) ---

class ForecastOut(BaseModel):
    trip_id: str
    late_threshold_min: int
    expected_delay_min: int | None = Field(description="Retard previst; null si no hi ha cap dada")
    late_probability: float | None = Field(ge=0, le=1, description="Probabilitat d'arribar tard")
    confidence: Literal["alta", "mitjana", "baixa"] | None
    cancelled: bool
    official_min: int | None = Field(description="Retard que diu Renfe ara mateix")
    reports_min: float | None = Field(description="Mitjana ponderada dels reports dels últims 30 min")
    reports_count: int
    history_avg_min: float | None = Field(description="Retard mitjà aquest dia de la setmana")
    history_late_ratio: float | None
    history_days: int


# --- Moderació (RF-41) ---

class ModerationReportOut(BaseModel):
    id: int
    trip_id: str
    user_id: int
    username: str
    category: str
    observed_delay_min: int | None
    comment: str | None
    status: Literal["per_confirmar", "fiable", "descartat", "eliminat"]
    created_at: datetime
    confirmations: int
    denials: int


class ModerationUserOut(BaseModel):
    id: int
    username: str
    role: Literal["viatger", "admin"]
    blocked: bool
    reports: int
    evaluated: int
    hits: int
    reputation: float = Field(ge=0, le=1, description="Calculada amb la fórmula a partir de l'historial")


GoogleLoginOut.model_rebuild()
