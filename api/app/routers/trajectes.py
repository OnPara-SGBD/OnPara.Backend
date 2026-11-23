"""Bloc 2 · Horaris, trajectes i cartera: endpoints de l'API.

- GET    /stations?q=            cerca d'estacions tolerant a errors (RF-04)
- GET    /stations/near          estacions a prop d'on ets (RF-04)
- GET    /stations/popular       les estacions més buscades (RF-04)
- GET    /trips?from=&to=        trens que fan un trajecte a partir d'ara (RF-05)
- GET    /trips/next             el proper tren disponible, si la cerca surt buida (RF-05)
- GET    /trips/transfers        trajectes amb un transbord, si no n'hi ha cap de directe (RF-05)
- GET    /trips/bench            l'horari llegit de PostgreSQL i de la memòria cau de Redis: quant tarda
- GET    /trips/recent           trajectes que he consultat sense guardar (RF-10)
- GET    /tickets                la meva cartera: avui, propers i anteriors (RF-06, RF-09)
- POST   /tickets                guardar un tren a la cartera (RF-06)
- DELETE /tickets/{ticket_id}    treure'l de la cartera
- POST   /tickets/scan           llegir l'origen, la destinació i l'hora d'una foto del bitllet (RF-08)
- GET    /habituals              els meus trajectes habituals (RF-07)
- POST   /habituals              cada dia triat, el tren d'aquella hora va sol a la cartera (RF-07)
- PATCH  /habituals/{id}         canviar-ne els dies o l'avís
- DELETE /habituals/{id}         deixar de fer-lo
- GET    /avisos                 els últims avisos abans de sortir (RF-07)
- WS     /ws/avisos?token=       els avisos en directe (Pub/Sub de Redis)

Cada endpoint crida el servei del bloc (app/services/trajectes.py).
"""

from datetime import date, time
from typing import Annotated

import asyncio
import contextlib

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, WebSocket, WebSocketDisconnect, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth import CurrentUser, current_user
from app.config import settings
from app.repositories.redis_repo import redis
from app.repositories.trajectes_repo import HabitualExists, TicketExists, avisos_channel, horari_timing
from app.repositories import trajectes_repo
from app.schemas.trajectes import (
    AvisOut,
    HabitualIn,
    HabitualOut,
    HabitualPatch,
    HorariBenchOut,
    RecentSearchOut,
    StationNearOut,
    StationOut,
    StationPopularOut,
    StationRef,
    TicketIn,
    TicketOut,
    TicketScanOut,
    TransferOut,
    TripOptionOut,
)
from app.services import ocr
from app.services import trajectes as service
from app.services import usuaris as usuaris_service

router = APIRouter(tags=["Bloc 2 · Horaris, trajectes i cartera"])

UserDep = Annotated[CurrentUser, Depends(current_user)]
_bearer = HTTPBearer(auto_error=False)


async def optional_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser | None:
    """L'usuari, si n'hi ha; un visitant sense compte també pot buscar trens (RF-03).

    Amb un token que no val sí que dona 401, perquè l'app sàpiga que ha de tornar a entrar.
    """
    if credentials is not None:
        return await current_user(credentials)
    if not settings.auth_demo_fallback:
        return None
    try:
        return await current_user(None)  # usuari demo, en desenvolupament
    except HTTPException:
        return None


@router.get("/stations/near", summary="Estacions a prop d'on ets, la més propera primer (RF-04)")
async def near_stations(
    lat: Annotated[float, Query(ge=-90, le=90, description="Latitud, del GPS del mòbil")],
    lon: Annotated[float, Query(ge=-180, le=180, description="Longitud")],
) -> list[StationNearOut]:
    return await service.near_stations(lat, lon)


@router.get("/stations/popular", summary="Les estacions que més busquen els usuaris (RF-04)")
async def popular_stations() -> list[StationPopularOut]:
    return await service.popular_stations()


@router.get("/stations", summary="Buscar estacions, encara que estigui mal escrit (RF-04)")
async def search_stations(
    q: Annotated[str, Query(min_length=1, max_length=60, description='Text escrit: "girona", "Barna Sants"...')],
) -> list[StationOut]:
    return await service.search_stations(q)


@router.get("/trips/recent", summary="Trajectes que he consultat sense guardar-los (RF-10)")
async def recent_trips(user: UserDep) -> list[RecentSearchOut]:
    return await service.recent_searches(user.id)


@router.get("/trips/transfers", summary="Trajectes amb un transbord, per quan no hi ha tren directe (RF-05)")
async def find_transfers(
    origin: Annotated[str, Query(alias="from", min_length=1, max_length=50, description="stop_id de l'origen")],
    destination: Annotated[str, Query(alias="to", min_length=1, max_length=50, description="stop_id de la destinació")],
    day: Annotated[date | None, Query(alias="date", description="Un altre dia (per defecte, avui a partir d'ara)")] = None,
    after: Annotated[time | None, Query(description="A partir d'aquesta hora, HH:MM (per defecte, ara)")] = None,
) -> list[TransferOut]:
    if origin == destination:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "L'origen i la destinació són la mateixa estació.")
    return await service.find_transfers(origin, destination, day, after)


@router.get("/trips/next", summary="El proper tren disponible d'un trajecte, fins a 14 dies endavant (RF-05)")
async def next_trip(
    origin: Annotated[str, Query(alias="from", min_length=1, max_length=50, description="stop_id de l'origen")],
    destination: Annotated[str, Query(alias="to", min_length=1, max_length=50, description="stop_id de la destinació")],
    day: Annotated[date | None, Query(alias="date", description="Des de quin dia (per defecte, avui)")] = None,
    after: Annotated[time | None, Query(description="Des de quina hora d'aquell dia, HH:MM (per defecte, ara)")] = None,
) -> TripOptionOut | None:
    if origin == destination:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "L'origen i la destinació són la mateixa estació.")
    return await service.next_trip(origin, destination, day, after)


@router.get(
    "/trips/bench",
    summary="Quant tarda llegir l'horari d'un dia de PostgreSQL i de Redis (només administradors)",
    responses={403: {"description": "No ets administrador"}},
)
async def bench_trips(
    origin: Annotated[str, Query(alias="from", min_length=1, max_length=50)],
    destination: Annotated[str, Query(alias="to", min_length=1, max_length=50)],
    user: UserDep,
    day: Annotated[date | None, Query(alias="date")] = None,
) -> HorariBenchOut:
    # Cada crida fa 10 consultes: és per a la demo, no per a qualsevol (la nota de l'app també és només per a admins)
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Només per a administradors.")
    return await service.bench(origin, destination, day)


@router.get("/trips", summary="Trens que fan un trajecte, a partir d'ara o del dia i l'hora que triïs (RF-05)")
async def find_trips(
    origin: Annotated[str, Query(alias="from", min_length=1, max_length=50, description="stop_id de l'origen")],
    destination: Annotated[str, Query(alias="to", min_length=1, max_length=50, description="stop_id de la destinació")],
    user: Annotated[CurrentUser | None, Depends(optional_user)],
    response: Response,
    day: Annotated[date | None, Query(alias="date", description="Un altre dia (per defecte, avui a partir d'ara)")] = None,
    after: Annotated[
        time | None, Query(description="Trens que surten a partir d'aquesta hora, HH:MM (per defecte, ara)")
    ] = None,
) -> list[TripOptionOut]:
    if origin == destination:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "L'origen i la destinació són la mateixa estació.")
    timing: list[tuple[str, float]] = []
    horari_timing.set(timing)
    trips = await service.find_trips(origin, destination, day, after)
    if user is not None:
        await service.remember_search(user.id, origin, destination)
    if timing:
        # D'on ha sortit l'horari (la primera lectura de la petició): redis o postgres, i quant ha tardat
        source, ms = timing[-1]
        response.headers["X-Horari-Font"] = source
        response.headers["Server-Timing"] = f'horari;dur={ms:.2f};desc="{source}"'
    return trips


# --- Cartera ---------------------------------------------------------------------------

@router.get("/tickets", summary="La meva cartera: el tren d'avui, els propers i els anteriors (RF-06, RF-09)")
async def list_tickets(user: UserDep) -> list[TicketOut]:
    return await service.list_tickets(user.id)


@router.post(
    "/tickets",
    status_code=status.HTTP_201_CREATED,
    summary="Guardar un tren a la cartera (RF-06)",
    responses={
        404: {"description": "El tren no fa aquest trajecte"},
        409: {"description": "Ja el tens a la cartera"},
    },
)
async def add_ticket(body: TicketIn, user: UserDep) -> TicketOut:
    try:
        return await service.add_ticket(user.id, body)
    except service.TripNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquest tren no fa aquest trajecte.") from None
    except TicketExists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Aquest tren ja és a la teva cartera.") from None


@router.post(
    "/tickets/scan",
    summary="Escanejar un bitllet: origen, destinació, dia i hora (RF-08)",
    responses={
        413: {"description": "La foto fa més de 8 MB"},
        415: {"description": "No és una imatge"},
        429: {"description": "Massa bitllets escanejats l'última hora"},
        503: {"description": "El servidor no té Tesseract instal·lat"},
    },
)
async def scan_ticket(user: UserDep, photo: Annotated[UploadFile, File(description="Foto del bitllet")]) -> TicketScanOut:
    # Tesseract tarda uns segons per foto: com a molt 10 per hora i usuari (INCR + EXPIRE, com els reports del bloc 3)
    if await trajectes_repo.count_scan(user.id, ocr.SCAN_WINDOW_S) > ocr.MAX_SCANS:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Has escanejat massa bitllets. Torna-ho a provar d'aquí una estona."
        )
    data = await photo.read(ocr.MAX_IMAGE_BYTES + 1)
    if len(data) > ocr.MAX_IMAGE_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "La foto és massa gran (màxim 8 MB).")
    try:
        # Tesseract tarda uns segons i no és async: es fa en un fil a part per no aturar l'API
        text = await run_in_threadpool(ocr.read_image, data)
    except ocr.UnreadableImage:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Aquest fitxer no és una foto.") from None
    except (ImportError, OSError, RuntimeError):  # sense Tesseract o sense els idiomes
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "L'escàner no està disponible ara mateix.") from None
    scan = ocr.parse_ticket(text, await trajectes_repo.all_stations())
    return TicketScanOut(
        origin=StationRef(stop_id=scan.origin[0], name=scan.origin[1]) if scan.origin else None,
        destination=StationRef(stop_id=scan.destination[0], name=scan.destination[1]) if scan.destination else None,
        service_date=scan.day,
        departure=scan.departure.strftime("%H:%M") if scan.departure else None,
    )


# --- Trajectes habituals i avisos (RF-07) -------------------------------------------------

@router.get("/habituals", summary="Els meus trajectes habituals (RF-07)")
async def list_habituals(user: UserDep) -> list[HabitualOut]:
    return await service.list_habituals(user.id)


@router.post(
    "/habituals",
    status_code=status.HTTP_201_CREATED,
    summary="Fer habitual un trajecte: cada dia triat, el tren d'aquella hora va sol a la cartera (RF-07)",
    responses={409: {"description": "Ja el tens"}, 422: {"description": "Cap dia triat surt un tren a aquella hora"}},
)
async def create_habitual(body: HabitualIn, user: UserDep) -> HabitualOut:
    if body.origin_stop_id == body.destination_stop_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "L'origen i la destinació són la mateixa estació.")
    try:
        return await service.create_habitual(user.id, body)
    except service.NoTrainAtThatTime:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Cap dels dies triats surt un tren a aquella hora."
        ) from None
    except HabitualExists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ja tens aquest trajecte com a habitual.") from None


@router.patch(
    "/habituals/{habitual_id}",
    summary="Canviar els dies o l'avís d'un habitual (RF-07)",
    responses={404: {"description": "No és teu"}, 422: {"description": "Cap dia triat surt un tren a aquella hora"}},
)
async def update_habitual(habitual_id: int, body: HabitualPatch, user: UserDep) -> HabitualOut:
    try:
        return await service.update_habitual(user.id, habitual_id, body)
    except service.HabitualNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquest habitual no és teu.") from None
    except service.NoTrainAtThatTime:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Cap dels dies triats surt un tren a aquella hora."
        ) from None


@router.delete("/habituals/{habitual_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Deixar de fer-lo habitual")
async def delete_habitual(habitual_id: int, user: UserDep) -> Response:
    try:
        await service.delete_habitual(user.id, habitual_id)
    except service.HabitualNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquest habitual no és teu.") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/avisos", summary="Els últims avisos abans de sortir (RF-07)")
async def list_avisos(user: UserDep) -> list[AvisOut]:
    return await service.list_avisos(user.id)


@router.websocket("/ws/avisos")
async def avisos_ws(websocket: WebSocket, token: str = "") -> None:
    """Els avisos en directe: SUBSCRIBE user:{id}:avisos i reenviar cada missatge (JSON d'AvisOut).

    El navegador no pot posar capçaleres a un WebSocket: el token va a l'adreça (?token=...).
    """
    try:
        user = await usuaris_service.user_from_token(token)
    except (usuaris_service.InvalidToken, usuaris_service.BlockedUser):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    pubsub = redis.pubsub()
    await pubsub.subscribe(avisos_channel(user.id))

    async def forward() -> None:
        async for message in pubsub.listen():
            if message.get("type") == "message":
                await websocket.send_text(message["data"])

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
        await pubsub.unsubscribe()
        await pubsub.aclose()


@router.delete(
    "/tickets/{ticket_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Treure un trajecte de la cartera",
    responses={404: {"description": "No és a la teva cartera"}},
)
async def delete_ticket(ticket_id: int, user: UserDep) -> Response:
    try:
        await service.delete_ticket(user.id, ticket_id)
    except service.TicketNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aquest trajecte no és a la teva cartera.") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
