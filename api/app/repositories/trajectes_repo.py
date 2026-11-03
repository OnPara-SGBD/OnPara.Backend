"""Bloc 2 · Horaris, trajectes i cartera: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc: l'índex d'estacions de Redis Search (vegeu db/redis/KEYS.md).

Les connexions són compartides:

    from app.repositories.redis_repo import redis   # client de Redis (async)
    from app.repositories.pg_repo import pool       # connexions a PostgreSQL

    async def train_state(trip_id: str) -> dict[str, str]:
        return await redis.hgetall(f"train:{trip_id}")
"""
