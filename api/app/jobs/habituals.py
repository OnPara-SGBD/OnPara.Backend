"""Bloc 2 · Job dels trajectes habituals (RF-07): cada dia, el tren de cada habitual va sol a la cartera.

Sense aquest job, el tren d'un habitual (i el seu avís) només es posava a la cartera quan l'usuari
obria la Cartera o l'Inici. Si un dia no obria l'app, no rebia l'avís, que és justament quan cal.

Cada 10 minuts, per a cada usuari amb habituals, crida services.trajectes.materialize_habituals:
el mateix codi que la Cartera (sense SQL repetit). Gràcies a la marca user:{id}:habituals:{dia}
de Redis, només fa feina de veritat el primer cop de cada dia; la resta és un EXISTS per usuari.

S'executa com un servei del docker-compose (habituals), amb la mateixa imatge que l'API.
"""

import asyncio
import logging

from app.repositories import pg_repo, trajectes_repo
from app.services import trajectes as service

log = logging.getLogger("habituals")

EVERY_S = 10 * 60


async def run_once() -> int:
    """Posa a la cartera els trens d'avui i demà de tots els habituals. Retorna quants usuaris ha mirat."""
    users = await trajectes_repo.users_with_habituals()
    for user_id in users:
        try:
            await service.materialize_habituals(user_id)
        except Exception:  # un usuari amb dades estranyes no ha d'aturar els altres
            log.exception("No s'han pogut posar a la cartera els habituals de l'usuari %s", user_id)
    return len(users)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    await pg_repo.open_pool()
    log.info("Job dels habituals en marxa: cada %s min", EVERY_S // 60)
    try:
        while True:
            try:
                count = await run_once()
                log.info("Habituals mirats de %s usuaris", count)
            except Exception:  # PostgreSQL o Redis no responen: es torna a provar a la propera volta
                log.exception("Volta dels habituals fallida")
            await asyncio.sleep(EVERY_S)
    finally:
        await pg_repo.close_pool()


if __name__ == "__main__":
    asyncio.run(main())
