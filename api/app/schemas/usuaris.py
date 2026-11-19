"""Bloc 4: dades que entren i surten dels endpoints d'usuaris."""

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
