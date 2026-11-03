"""Bloc 4 · Usuaris, reputació i històric: endpoints de l'API.

Previstos: POST /auth/register, POST /auth/login, GET /trains/{trip_id}/stats i el perfil.
Cada endpoint crida el servei del bloc (app/services/usuaris.py).
"""

from fastapi import APIRouter

router = APIRouter(tags=["Bloc 4 · Usuaris, reputació i històric"])
