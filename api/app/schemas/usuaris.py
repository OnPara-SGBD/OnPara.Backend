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
    stats: StatsOut
    movements: list[MovementOut]
