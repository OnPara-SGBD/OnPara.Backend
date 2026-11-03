"""GET /health: comprova que l'API funciona i veu Redis i PostgreSQL."""

from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Response

from app.repositories import pg_repo, redis_repo
from app.schemas.health import HealthOut

router = APIRouter(tags=["sistema"])


async def _ok(check: Callable[[], Awaitable[bool]]) -> bool:
    try:
        return await check()
    except Exception:
        return False


@router.get("/health", summary="Estat de l'API i de les bases de dades")
async def health(response: Response) -> HealthOut:
    redis_ok = await _ok(redis_repo.ping)
    postgres_ok = await _ok(pg_repo.ping)
    if not (redis_ok and postgres_ok):
        response.status_code = 503
    return HealthOut(
        api="ok",
        redis="ok" if redis_ok else "error",
        postgres="ok" if postgres_ok else "error",
    )
