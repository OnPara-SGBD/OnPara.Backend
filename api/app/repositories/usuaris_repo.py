"""Bloc 4 · Usuaris, reputació i històric: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc: rep:ranking i les Time Series de retards (vegeu db/redis/KEYS.md).

Les connexions són compartides:

    from app.repositories.redis_repo import redis   # client de Redis (async)
    from app.repositories.pg_repo import pool       # connexions a PostgreSQL

    async def train_state(trip_id: str) -> dict[str, str]:
        return await redis.hgetall(f"train:{trip_id}")
"""
