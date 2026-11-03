"""Connexió a Redis compartida per tota l'API.

Les comandes de cada bloc van al seu fitxer (directe_repo.py, trajectes_repo.py,
reports_repo.py, usuaris_repo.py). Les claus i els seus camps són a db/redis/KEYS.md.
"""

from redis.asyncio import Redis

from app.config import settings

# decode_responses=True: Redis retorna str en lloc de bytes
redis = Redis.from_url(settings.redis_url, decode_responses=True)


async def ping() -> bool:
    return await redis.ping()


async def close() -> None:
    await redis.aclose()
