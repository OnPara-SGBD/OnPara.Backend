"""Qui fa la petició: la dependència current_user.

PROVISIONAL (bloc 0). Mentre el bloc 4 no faci el login, tothom és l'usuari de
prova "demo" que crea scripts/seed_demo.py. Així els endpoints que necessiten
sessió (cartera, reports, check-in...) ja es poden programar i provar.

Com es fa servir en un endpoint:

    from typing import Annotated
    from fastapi import Depends
    from app.auth import CurrentUser, current_user

    @router.post("/tickets")
    async def add_ticket(user: Annotated[CurrentUser, Depends(current_user)]):
        ...  # user.id, user.username, user.role

Bloc 4: substitueix el cos de current_user per la validació del token JWT, però
mantén el nom i el que retorna (CurrentUser). Així ningú més haurà de canviar res.
"""

from dataclasses import dataclass

from fastapi import HTTPException, status

from app.repositories.pg_repo import pool

DEMO_USERNAME = "demo"


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    role: str  # 'viatger' o 'admin'


async def current_user() -> CurrentUser:
    async with pool.connection(timeout=3) as conn:
        cur = await conn.execute(
            "SELECT id, username, role FROM users WHERE lower(username) = %s",
            (DEMO_USERNAME,),
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "No hi ha l'usuari de prova. Executa: docker compose exec api python scripts/seed_demo.py",
        )
    return CurrentUser(id=row[0], username=row[1], role=row[2])
