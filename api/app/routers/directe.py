"""Bloc 1 · Renfe en directe i mapa: endpoints de l'API.

Previstos: GET /trains/{trip_id}, GET /map/trains, GET /map/lines i WS /ws/map.
Cada endpoint crida el servei del bloc (app/services/directe.py).
"""

from fastapi import APIRouter

router = APIRouter(tags=["Bloc 1 · Renfe en directe i mapa"])
