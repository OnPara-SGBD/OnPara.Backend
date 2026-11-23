"""Bloc 2: dades que entren i surten dels endpoints d'estacions, trajectes i cartera.

El frontend en genera els tipus amb `npm run gen:api`.
"""

from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

TrainStatus = Literal["programat", "en_curs", "cancellat", "finalitzat"]


class StationOut(BaseModel):
    stop_id: str = Field(examples=["71801"])
    name: str = Field(examples=["Barcelona-Sants"])
    lines: list[str] = Field(description="Línies que hi paren", examples=[["R11", "R2"]])


class StationNearOut(StationOut):
    distance_m: int = Field(description="Metres fins a l'estació, en línia recta")


class StationPopularOut(StationOut):
    searches: int = Field(description="Quantes vegades l'han buscada els usuaris")


class StationRef(BaseModel):
    stop_id: str
    name: str


class LiveOut(BaseModel):
    """L'estat en directe del tren, llegit de train:{trip_id} (Redis, bloc 1)."""

    status: TrainStatus | None = None
    delay_s: int | None = Field(default=None, description="Retard oficial en segons; negatiu si va avançat")
    next_stop_id: str | None = None
    next_stop_name: str | None = None
    updated_at: str | None = Field(default=None, description="Quan va arribar la dada de Renfe (ISO 8601, UTC)")


class TripOptionOut(BaseModel):
    """Un tren que fa el trajecte demanat (RF-05)."""

    trip_id: str = Field(examples=["5122J15770R11"])
    service_date: date
    route: str = Field(examples=["R11"])
    route_color: str | None = Field(default=None, description="Color oficial de la línia, sense #")
    headsign: str | None = Field(default=None, description="Destinació final del tren")
    departure: str = Field(description="Sortida programada de l'origen, HH:MM", examples=["08:05"])
    arrival: str = Field(description="Arribada programada a la destinació, HH:MM", examples=["09:24"])
    departure_at: datetime = Field(description="Sortida programada, amb data i zona horària")
    arrival_at: datetime
    duration_min: int
    live: LiveOut | None = Field(default=None, description="Null si Renfe encara no en dona dades")


class TransferOut(BaseModel):
    """Un trajecte amb un transbord (RF-05): dos trens i on es canvia."""

    legs: list[TripOptionOut] = Field(description="Els dos trens, en ordre: fins al transbord i des del transbord")
    transfer: StationRef = Field(description="L'estació on es canvia de tren")
    wait_min: int = Field(description="Minuts d'espera a l'estació de transbord, segons l'horari")
    departure: str = Field(examples=["08:12"])
    arrival: str = Field(examples=["09:40"])
    duration_min: int
    at_risk: bool = Field(
        description="Amb el retard en directe, potser no s'arriba a temps al segon tren (menys de 2 min per canviar)"
    )


class HorariBenchOut(BaseModel):
    """La mateixa consulta de l'horari feta a PostgreSQL i llegida de la memòria cau de Redis."""

    postgres_ms: float = Field(description="Mediana del JOIN de stop_times + calendari a PostgreSQL")
    redis_ms: float = Field(description="Mediana del GET de la memòria cau de Redis (i llegir-ne el JSON)")
    trains: int = Field(description="Quants trens fan aquest trajecte aquell dia")
    runs: int


class RecentSearchOut(BaseModel):
    """Un trajecte que l'usuari ha consultat sense guardar-lo (RF-10)."""

    origin: StationRef
    destination: StationRef
    next_trip: TripOptionOut | None = Field(description="El proper tren que fa aquest trajecte, si n'hi ha avui")


# --- Cartera (RF-06, RF-09, RF-10) ------------------------------------------


class TicketIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    trip_id: str = Field(min_length=1, max_length=100, examples=["demo-R11-0805"])
    origin_stop_id: str = Field(min_length=1, max_length=50, examples=["demo-girona"])
    destination_stop_id: str = Field(min_length=1, max_length=50, examples=["demo-sants"])
    service_date: date | None = Field(default=None, description="Dia del viatge. Per defecte, avui")
    source: Literal["manual", "ocr"] = Field(default="manual", description="ocr si s'ha omplert escanejant el bitllet")


class TicketScanOut(BaseModel):
    """El que s'ha llegit d'un bitllet escanejat (RF-08). Tot pot faltar: l'usuari ho revisa."""

    origin: StationRef | None
    destination: StationRef | None
    service_date: date | None = Field(description="Dia del viatge que hi ha imprès")
    departure: str | None = Field(description="Hora de sortida que hi ha impresa, HH:MM", examples=["08:05"])


class TicketOut(BaseModel):
    id: int
    trip_id: str
    service_date: date
    origin: StationRef
    destination: StationRef
    route: str | None = Field(description="Null si el tren ja no és a l'horari de Renfe")
    route_color: str | None = None
    headsign: str | None = None
    departure: str | None = Field(description="Sortida programada de l'origen, HH:MM")
    arrival: str | None = Field(description="Arribada programada a la destinació, HH:MM")
    departure_at: datetime | None = None
    arrival_at: datetime | None = None
    next_stop_scheduled: str | None = Field(
        default=None, description="Hora programada a la propera parada del tren (HH:MM), si va en directe"
    )
    source: Literal["manual", "ocr"]
    when: Literal["avui", "proper", "anterior"] = Field(
        description="avui: el proper tren d'avui que encara no ha arribat; proper: més endavant; anterior: ja ha arribat"
    )
    live: LiveOut | None = None
    final_delay_s: int | None = Field(
        default=None, description="Retard amb què va arribar (només els anteriors), si se sap (RF-09)"
    )
    reports: int = Field(
        default=0, description="Avisos dels viatgers en aquest tren les últimes hores (bloc 3). Només els d'avui"
    )
    habitual: bool = Field(default=False, description="Si l'ha posat a la cartera un trajecte habitual (RF-07)")


Weekday = Annotated[int, Field(ge=0, le=6)]


class HabitualIn(BaseModel):
    """Un trajecte que l'usuari fa sovint: cada dia triat, el tren d'aquella hora va sol a la cartera (RF-07)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    origin_stop_id: str = Field(min_length=1, max_length=50, examples=["79300"])
    destination_stop_id: str = Field(min_length=1, max_length=50, examples=["71801"])
    departure: time = Field(description="Hora de sortida de l'origen, HH:MM", examples=["08:05"])
    weekdays: list[Weekday] = Field(
        min_length=1, max_length=7, description="Dies de la setmana: 0 dilluns ... 6 diumenge", examples=[[0, 1, 2, 3, 4]]
    )
    remind_min: int = Field(default=15, ge=0, le=120, description="Quants minuts abans avisar (0: no avisar)")


class HabitualPatch(BaseModel):
    """Què es pot canviar d'un habitual: els dies i l'avís. Per canviar de tren (l'hora), se'n fa un de nou."""

    model_config = ConfigDict(extra="forbid")

    weekdays: list[Weekday] | None = Field(default=None, min_length=1, max_length=7, examples=[[0, 2, 4]])
    remind_min: int | None = Field(default=None, ge=0, le=120)


class HabitualOut(BaseModel):
    id: int
    origin: StationRef
    destination: StationRef
    departure: str = Field(examples=["08:05"])
    weekdays: list[int]
    remind_min: int


class AvisOut(BaseModel):
    """Un avís abans de sortir (RF-07), el mateix que arriba pel WebSocket /ws/avisos."""

    id: str
    ticket_id: int
    trip_id: str
    title: str = Field(examples=["El teu tren surt d'aquí 15 min"])
    body: str = Field(examples=["R11 08:05 Girona → Barcelona-Sants · porta +7 min, sortirà a les 08:12"])
    tone: Literal["ok", "late", "cancelled", "unknown"]
    created_at: str
