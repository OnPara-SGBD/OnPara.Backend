# Endpoints de reports, check-in, vots, parades i WebSocket

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, status

from app.auth import CurrentUser, current_user
from app.repositories import reports_repo
from app.repositories.redis_repo import redis
from app.schemas.reports import (
    CheckinIn,
    CheckinOut,
    ReportIn,
    ReportOut,
    TrainStopsOut,
    VoteIn,
    VoteOut,
)
from app.services import reports as service

router = APIRouter(tags=["Bloc 3 · Reports i temps real"])

UserDep = Annotated[CurrentUser, Depends(current_user)]


@router.post("/trips/{trip_id}/checkin", summary="Indicar que he pujat al tren")
async def checkin(trip_id: str, user: UserDep, body: CheckinIn | None = None) -> CheckinOut:
    return await service.checkin(trip_id, user, body)


@router.get("/trips/{trip_id}/reports", summary="Reports actius d'un tren")
async def list_reports(trip_id: str, user: UserDep) -> list[ReportOut]:
    return await service.list_reports(trip_id, user)


@router.post("/reports", status_code=status.HTTP_201_CREATED, summary="Enviar un report nou")
async def create_report(body: ReportIn, user: UserDep) -> ReportOut:
    return await service.create_report(body, user)


@router.post("/reports/{report_id}/vote", summary="Confirmar (+1) o desmentir (-1) un report")
async def vote_report(report_id: int, body: VoteIn, user: UserDep) -> VoteOut:
    return await service.vote_report(report_id, body.vote, user)


@router.get("/trains/{trip_id}/stops", summary="Parades del tren amb hora programada i prevista")
async def train_stops(trip_id: str, user: UserDep) -> TrainStopsOut:
    return await service.get_train_stops(trip_id, user)


@router.websocket("/ws/trips/{trip_id}")
async def trip_live_ws(websocket: WebSocket, trip_id: str) -> None:
    await websocket.accept()
    channel = reports_repo.trip_channel(trip_id)
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)

    async def forward_redis() -> None:
        try:
            async for message in pubsub.listen():
                if message.get("type") == "message":
                    await websocket.send_text(str(message["data"]))
        except WebSocketDisconnect:
            return

    async def watch_disconnect() -> None:
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            return

    forward_task = asyncio.create_task(forward_redis())
    disconnect_task = asyncio.create_task(watch_disconnect())
    try:
        _, pending = await asyncio.wait(
            {forward_task, disconnect_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
