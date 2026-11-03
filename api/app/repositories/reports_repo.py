"""Bloc 3 · Reports i temps real: totes les comandes de Redis i les consultes SQL del bloc.

Claus de Redis del bloc: stream:reports, trip:{trip_id}:reports, incident:{report_id}, ratelimit:{user_id} (vegeu db/redis/KEYS.md).

Les connexions són compartides:

    from app.repositories.redis_repo import redis   # client de Redis (async)
    from app.repositories.pg_repo import pool       # connexions a PostgreSQL

    async def train_state(trip_id: str) -> dict[str, str]:
        return await redis.hgetall(f"train:{trip_id}")
"""
