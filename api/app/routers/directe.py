"""Bloc 1 · Renfe en directe i mapa: endpoints de l'API.

- GET /trains/{trip_id}  estat en directe d'un tren (RF-11, RF-13, RF-15, RNF-03)
- GET /map/trains        tots els trens que circulen, amb la posició (RF-30, RF-31)
- GET /map/lines         recorreguts de les línies de Rodalies (RF-30)
- WS  /ws/map            els canvis dels trens en directe (canal trains:all, RD-05)
- GET /map/stations      les estacions del mapa (Redis Search)
- GET /map/stations/{id}/arrivals  els propers trens que hi passaran, amb el retard (RF-11, RF-30)
- GET /map/trains/{id}/path        el trajecte d'un tren: traçat i parades (RF-30)

Són públics: un visitant sense compte també pot veure els trens (RF-03).
Cada endpoint crida el servei del bloc (app/services/directe.py).
"""

import asyncio
import contextlib

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect, status

from app.repositories import directe_repo
from app.repositories.redis_repo import redis
from app.schemas.directe import MapLineOut, MapStationOut, StationArrivalsOut, TrainOut, TrainPathOut
from app.services import directe as service

router = APIRouter(tags=["Bloc 1 · Renfe en directe i mapa"])


@router.get(
    "/trains/{trip_id}",
    summary="Estat en directe d'un tren (RF-11)",
    responses={404: {"description": "Renfe no en diu res ara mateix (no circula o ja fa més de 2 h que ha acabat)"}},
)
async def get_train(trip_id: str) -> TrainOut:
    train = await service.get_train(trip_id)
    if train is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquest tren no té dades en directe ara mateix.")
    return train


@router.get("/map/trains", summary="Trens que circulen ara, amb la posició (RF-30)")
async def map_trains(route: str | None = Query(default=None, max_length=10, description="Només una línia: R1, R11...")) -> list[TrainOut]:
    return await service.get_map_trains(route)


@router.get("/map/lines", summary="Recorreguts de les línies de Rodalies (RF-30)")
async def map_lines() -> list[MapLineOut]:
    return await service.get_map_lines()


@router.get("/map/stations", summary="Estacions de Rodalies per al mapa (RF-30)")
async def map_stations() -> list[MapStationOut]:
    return await service.get_map_stations()


@router.get(
    "/map/stations/{stop_id}/arrivals",
    summary="Propers trens que passaran per una estació, amb el retard de Renfe (RF-11, RF-30)",
    responses={404: {"description": "No hi ha cap estació amb aquest stop_id"}},
)
async def station_arrivals(stop_id: str) -> StationArrivalsOut:
    arrivals = await service.get_station_arrivals(stop_id)
    if arrivals is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquesta estació no existeix.")
    return arrivals


@router.get(
    "/map/trains/{trip_id}/path",
    summary="Trajecte d'un tren: el traçat de la via i les parades, amb les que ja ha fet (RF-30)",
    responses={404: {"description": "Aquest tren no és a l'horari"}},
)
async def train_path(trip_id: str) -> TrainPathOut:
    path = await service.get_train_path(trip_id)
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquest tren no és a l'horari.")
    return path


@router.websocket("/ws/map")
async def map_ws(websocket: WebSocket) -> None:
    """SUBSCRIBE trains:all i reenvia cada missatge al mapa: {"type": "estat", "train": {...}}."""
    await websocket.accept()
    pubsub = redis.pubsub()
    await pubsub.subscribe(directe_repo.MAP_CHANNEL)

    async def forward() -> None:
        async for message in pubsub.listen():
            if message.get("type") == "message":
                await websocket.send_text(str(message["data"]))

    async def until_closed() -> None:
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                await websocket.receive_text()

    tasks = [asyncio.create_task(forward()), asyncio.create_task(until_closed())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pubsub.unsubscribe()
        await pubsub.aclose()
