"""Bloc 2 · Horaris, trajectes i cartera: endpoints de l'API.

Previstos: GET /stations?q=, GET /trips?from=&to= i /tickets.
Cada endpoint crida el servei del bloc (app/services/trajectes.py).
"""

from fastapi import APIRouter

router = APIRouter(tags=["Bloc 2 · Horaris, trajectes i cartera"])
