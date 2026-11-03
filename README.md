# OnPara · Backend

Backend d'**OnPara**, la PWA que diu als viatgers de Rodalies el retard real del seu tren combinant les dades obertes de Renfe amb els reports dels passatgers. Treball de l'assignatura de Sistemes de Gestió de Bases de Dades.

Aquí hi ha les bases de dades (Redis 8 i PostgreSQL 17), la ingesta de dades de Renfe i l'API. L'app web és al repositori [OnPara.Frontend](https://github.com/OnPara-SGBD/OnPara.Frontend).

- Requeriments del projecte: [docs/requeriments.md](docs/requeriments.md)
- Stack i estructura: [docs/estructura.md](docs/estructura.md)
- Claus de Redis: [db/redis/KEYS.md](db/redis/KEYS.md)
- Taules de PostgreSQL: [db/postgres/init.sql](db/postgres/init.sql)

## Què s'engega

| Servei | Què és | Adreça |
|---|---|---|
| `redis` | Redis 8, l'SGBD principal | `localhost:6379` |
| `postgres` | PostgreSQL 17, dades que han de durar | `localhost:5432` |
| `api` | API en Python (FastAPI) | http://localhost:8000 |
| `ingest` | Recol·lector del feed de Renfe i workers | (no té adreça) |
| `redisinsight` | Per mirar què hi ha dins de Redis | http://localhost:5540 |

## Engegar-ho per primer cop

Només cal tenir **Docker Desktop** obert i **Git**. No cal instal·lar Python, Redis ni PostgreSQL.

```
git clone https://github.com/OnPara-SGBD/OnPara.Backend.git
cd OnPara.Backend
docker compose up --build
```

El primer cop tarda uns minuts perquè descarrega les imatges. Quan acabi, obre http://localhost:8000/health al navegador. Si tot va bé, hi veuràs:

```json
{"api": "ok", "redis": "ok", "postgres": "ok"}
```

La documentació interactiva de l'API és a http://localhost:8000/docs.

## Ordres útils

| Ordre | Què fa |
|---|---|
| `docker compose up` | Engega-ho tot (i mostra els logs) |
| `docker compose up -d` | Engega-ho tot en segon pla |
| `docker compose down` | Atura-ho tot (les dades es conserven) |
| `docker compose down -v` | Atura-ho i **esborra les dades** (torna a executar `init.sql`) |
| `docker compose up --build` | Torna a construir les imatges (després de canviar un `requirements.txt`) |
| `docker compose logs -f api` | Mira els logs d'un servei (`api`, `ingest`...) |
| `docker compose restart ingest` | Reinicia la ingesta després de canviar-ne el codi |
| `docker compose exec redis redis-cli` | Obre la consola de Redis |
| `docker compose exec postgres psql -U onpara` | Obre la consola de PostgreSQL |
| `docker compose exec api pytest` | Executa les proves de l'API |

L'API es reinicia sola quan guardes un fitxer de `api/`. La ingesta no: cal `docker compose restart ingest`.

## Mirar les bases de dades

- **Redis:** obre http://localhost:5540. El primer cop RedisInsight et demana que acceptis les seves condicions. Després hauria d'aparèixer la base **OnPara**; si no hi és, afegeix-la amb host `redis` i port `6379`.
- **PostgreSQL:** connecta-hi amb qualsevol client (DBeaver, l'extensió de VS Code...) a `localhost:5432`, usuari `onpara`, contrasenya `onpara`, base `onpara`.

## Estructura

```text
OnPara.Backend/
├── docker-compose.yml        # Tots els serveis
├── .env.example              # Valors que es poden canviar (opcional)
├── db/
│   ├── postgres/init.sql     # Esquema de PostgreSQL
│   └── redis/
│       ├── redis.conf        # AOF activat i límit de memòria
│       └── KEYS.md           # Totes les claus de Redis i el seu tipus
├── ingest/                   # Python: dades d'entrada
│   ├── collector.py          # Feed de Renfe → stream:feed
│   ├── load_gtfs.py          # Horari oficial → PostgreSQL
│   ├── workers/              # live, history, reputation, notifier
│   └── common/               # Configuració i bucle de consumer groups
├── api/                      # Python: FastAPI
│   ├── app/
│   │   ├── main.py           # Punt d'entrada
│   │   ├── routers/          # Un fitxer per mòdul de l'API
│   │   ├── services/         # Lògica de negoci
│   │   ├── repositories/     # redis_repo.py i pg_repo.py: tot l'accés a dades
│   │   └── schemas/          # Models de dades d'entrada i sortida
│   └── tests/
└── docs/                     # Requeriments i estructura del projecte
```

Una petició passa sempre per **router → service → repository**. Així totes les comandes de Redis queden juntes a `redis_repo.py` i totes les consultes SQL a `pg_repo.py`, que és el que s'ensenyarà a la presentació.

## Com treballem amb Git

Treballem directament a `main`, sense pull requests ni revisions. La norma és que, abans de pujar res, cadascú torni a baixar els canvis dels altres, resolgui els conflictes si n'hi ha i comprovi que tot funciona.

El primer cop, configura Git perquè ajunti sol els canvis dels altres (només cal fer-ho una vegada a cada PC):

```
git config --global pull.rebase false
```

El cicle de cada dia:

```
git switch main
git pull                     # 1. baixa el que han fet els altres
# ... programa i prova-ho ...
git add .
git commit -m "Què has fet"  # 2. guarda els canvis
git pull                     # 3. torna a baixar per si hi ha canvis nous
# si Git avisa de conflictes, resol-los i comprova que tot funciona (docker compose up)
git push                     # 4. puja
```

## Què falta (fase 1 del pla de treball)

- [ ] `ingest/load_gtfs.py`: carregar l'horari de Renfe a PostgreSQL (RD-09)
- [ ] `ingest/collector.py`: llegir el feed GTFS-RT de Renfe i escriure a `stream:feed` (RD-01, RT-07)
- [ ] `ingest/common/streams.py`: bucle de consumer groups amb ACK (RD-02, RNF-05)
- [ ] `ingest/workers/live.py`: estat de cada tren a `train:{trip_id}` i `trains:geo` (RD-03, RD-04)
- [ ] `ingest/workers/history.py`: històric de retards amb Redis Time Series (RF-37)
- [ ] Afegir els workers al `docker-compose.yml` quan estiguin fets
- [ ] Caddy i HTTPS per a la demo (RT-08)

## Problemes habituals

- **"port is already allocated"**: tens un altre programa fent servir aquell port (per exemple un PostgreSQL instal·lat al PC). Canvia el port de l'esquerra al `docker-compose.yml`, per exemple `"5433:5432"`.
- **He canviat `init.sql` i no es nota**: només s'executa amb la base buida. Fes `docker compose down -v` i torna-ho a engegar.
- **"Cannot connect to the Docker daemon"**: Docker Desktop no està obert.
