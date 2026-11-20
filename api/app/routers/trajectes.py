"""Bloc 2 · Horaris, trajectes i cartera: endpoints de l'API.

- GET    /stations?q=            cerca d'estacions tolerant a errors (RF-04)
- GET    /stations/near          estacions a prop d'on ets (RF-04)
- GET    /stations/popular       les estacions més buscades (RF-04)
- GET    /trips?from=&to=        trens que fan un trajecte a partir d'ara (RF-05)
- GET    /trips/next             el proper tren disponible, si la cerca surt buida (RF-05)
- GET    /trips/bench            l'horari llegit de PostgreSQL i de la memòria cau de Redis: quant tarda
- GET    /trips/recent           trajectes que he consultat sense guardar (RF-10)
- GET    /tickets                la meva cartera: avui, propers i anteriors (RF-06, RF-09)
- POST   /tickets                guardar un tren a la cartera (RF-06)
- DELETE /tickets/{ticket_id}    treure'l de la cartera
- POST   /tickets/scan           llegir l'origen, la destinació i l'hora d'una foto del bitllet (RF-08)

Cada endpoint crida el servei del bloc (app/services/trajectes.py).
"""

from datetime import date, time
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth import CurrentUser, current_user
from app.config import settings
from app.repositories.trajectes_repo import TicketExists, horari_timing
from app.repositories import trajectes_repo
from app.schemas.trajectes import (
    HorariBenchOut,
    RecentSearchOut,
    StationNearOut,
    StationOut,
    StationPopularOut,
    StationRef,
    TicketIn,
    TicketOut,
    TicketScanOut,
    TripOptionOut,
)
from app.services import ocr
from app.services import trajectes as service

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


@router.get("/trips/bench", summary="Quant tarda llegir l'horari d'un dia de PostgreSQL i de Redis")
async def bench_trips(
    origin: Annotated[str, Query(alias="from", min_length=1, max_length=50)],
    destination: Annotated[str, Query(alias="to", min_length=1, max_length=50)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> HorariBenchOut:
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
        503: {"description": "El servidor no té Tesseract instal·lat"},
    },
)
async def scan_ticket(user: UserDep, photo: Annotated[UploadFile, File(description="Foto del bitllet")]) -> TicketScanOut:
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
