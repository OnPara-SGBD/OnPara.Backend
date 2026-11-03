"""Bloc 3 · Reports i temps real: endpoints de l'API.

Previstos: POST /trips/{trip_id}/checkin, POST /reports, vots, GET /trains/{trip_id}/stops i WS /ws/trips/{trip_id}.
Cada endpoint crida el servei del bloc (app/services/reports.py).
"""

from fastapi import APIRouter

router = APIRouter(tags=["Bloc 3 · Reports i temps real"])
