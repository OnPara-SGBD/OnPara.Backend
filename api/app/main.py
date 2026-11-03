"""Punt d'entrada de l'API d'OnPara.

Documentació interactiva: http://localhost:8000/docs
Esquema OpenAPI (el frontend en genera els tipus): http://localhost:8000/openapi.json
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.repositories import pg_repo, redis_repo
from app.routers import health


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

# Cada mòdul de l'API és un router a app/routers/ (auth, stations, trips, tickets,
# reports, map, ws...). Quan en creïs un, afegeix-lo aquí.
app.include_router(health.router)
