"""Totes les comandes de Redis de l'API, juntes en un sol fitxer.

A la presentació es pot ensenyar aquest fitxer per veure com fem servir Redis.
Les claus i els seus tipus estan documentats a db/redis/KEYS.md.
"""

from redis.asyncio import Redis

from app.config import settings

# decode_responses=True: Redis retorna str en lloc de bytes
redis = Redis.from_url(settings.redis_url, decode_responses=True)


async def ping() -> bool:
    return await redis.ping()


async def close() -> None:
    await redis.aclose()
