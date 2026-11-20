"""Punt d'entrada de l'API d'OnPara.

Documentació interactiva: http://localhost:8000/docs
Esquema OpenAPI (el frontend en genera els tipus): http://localhost:8000/openapi.json
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.repositories import pg_repo, redis_repo
from app.routers import directe, health, monitor, reports, trajectes, usuaris


@asynccontextmanager
async def lifespan(app: FastAPI):
    await pg_repo.open_pool()
    yield
    await pg_repo.close_pool()
    await redis_repo.close()


app = FastAPI(
    title="OnPara API",
    version="0.1.0",
    description="API d'OnPara: retards reals i reports dels viatgers de Rodalies.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Un router per bloc (vegeu el document de repartiment de tasques). Ja hi són tots,
# així que per afegir un endpoint no cal tocar aquest fitxer.
app.include_router(health.router)
app.include_router(directe.router)    # Bloc 1 · Renfe en directe i mapa
app.include_router(trajectes.router)  # Bloc 2 · Horaris, trajectes i cartera
app.include_router(reports.router)    # Bloc 3 · Reports i temps real
app.include_router(usuaris.router)    # Bloc 4 · Usuaris, reputació i històric
app.include_router(monitor.router)    # Bloc 4 · Sota el capó: Redis en directe per a la demo
