# OnPara — Stack tecnològic i estructura del projecte

> Nota: a GitHub els dos repositoris es diuen **OnPara.Backend** (aquí onpara-backend) i **OnPara.Frontend** (aquí onpara-web), dins l'organització OnPara-SGBD.

El projecte es construeix amb Redis 8 com a SGBD principal, PostgreSQL de suport, backend en Python (FastAPI) i una PWA en React, repartit en dos repositoris: backend i frontend.

## 1. Stack recomanat

El criteri és que tot l'equip pugui tocar qualsevol part i que Redis sigui el protagonista, que és el que avalua l'assignatura.

| Capa                    | Tecnologia                            | Per què                                                   |
|-------------------------|---------------------------------------|-----------------------------------------------------------|
| SGBD principal          | Redis 8                               | El projecte es presenta sobre Redis                       |
| SGBD de suport          | PostgreSQL 17                         | Usuaris, horaris i reports: dades que han de durar        |
| Backend (tot)           | Python 3.12 + FastAPI                 | Un sol llenguatge; el recol·lector ja està fet en Python  |
| Frontend                | React + Vite + TypeScript, com a PWA  | El més documentat; PWA amb vite-plugin-pwa                |
| Mapa                    | Leaflet + OpenStreetMap               | Gratuït i sense clau d'API                                |
| Temps real cap al mòbil | WebSockets de FastAPI + Redis Pub/Sub | Un report arriba a tothom en menys d'1 s                  |
| Infraestructura         | Docker Compose + Caddy                | Caddy posa HTTPS automàtic, necessari per al GPS i la PWA |

## 2. Decisions justificades

### Redis 8 en lloc de Redis 7.4

Redis 8 porta de sèrie els mòduls que abans anaven a part (Time Series, JSON i el motor de cerca). Això permet guardar l'històric de retards a Redis Time Series en lloc de PostgreSQL, de manera que l'anàlisi ("arriba tard el 60% dels dilluns") també es fa amb Redis.

- Canvi necessari: imatge redis:8 al docker-compose.yml (ara hi diu redis:7.4-alpine).

<!-- -->

- ☐ Comprovar-ho el primer dia amb MODULE LIST o un TS.CREATE de prova.

### Python en lloc de C# per al backend

ASP.NET Core amb SignalR seria igual de vàlid, però Python encaixa millor en aquest equip:

- El recol·lector i els workers ja estan fets en Python, i tot el backend queda en un sol llenguatge.

- És el llenguatge que més segur que sap tothom, i l'enunciat demana que tots programin.

- redis-py suporta Streams, Time Series i Pub/Sub, i la majoria d'exemples de Redis són en Python.

Si els quatre membres dominen C#, feu servir .NET. El que cal evitar és barrejar dos llenguatges al backend.

### React per al frontend

React és el framework amb més exemples de PWA i de mapes (react-leaflet). L'app té 7 pantalles: si l'equip ja coneix Angular o Vue, qualsevol dels dos també serveix.

## 3. Repartiment de dades

Si una dada caduca en hores, s'ha de servir en mil·lisegons o és una sèrie temporal, va a Redis; si ha d'existir d'aquí a un mes amb integritat, va a PostgreSQL.

| Dada                               | SGBD       | Estructura                                         |
|------------------------------------|------------|----------------------------------------------------|
| Cua d'events (feed i reports)      | Redis      | Streams + consumer groups                          |
| Estat de cada tren                 | Redis      | Hash + TTL                                         |
| Posicions al mapa                  | Redis      | GEO                                                |
| Reports recents i incidències      | Redis      | Sorted Set + TTL                                   |
| Reputació actual i rànquing        | Redis      | Sorted Set                                         |
| Històric de retards                | Redis      | Time Series                                        |
| Notificacions en directe           | Redis      | Pub/Sub                                            |
| Antispam de reports                | Redis      | INCR + EXPIRE                                      |
| Horaris oficials (GTFS estàtic)    | PostgreSQL | Taules stations, routes, trips, stop_times, shapes |
| Usuaris i contrasenyes             | PostgreSQL | users                                              |
| Trajectes guardats i check-ins     | PostgreSQL | tickets, checkins                                  |
| Reports i vots (historial)         | PostgreSQL | reports, report_votes                              |
| Moviments de reputació (auditoria) | PostgreSQL | reputation_events                                  |

## 4. Estructura dels repositoris

El projecte es divideix en dos repositoris dins d'una organització de GitHub (p. ex. onpara-udg): onpara-backend amb les bases de dades, la ingesta i l'API, i onpara-web amb la PWA. A l'entrega es dona l'enllaç de l'organització.

### Repositori 1: onpara-backend

Conté tot el que toca Redis i PostgreSQL, i s'aixeca sencer amb docker compose up.

```text
onpara-backend/
├── docker-compose.yml # Redis, Postgres, Caddy, ingest, api
├── .env.example
├── README.md # Com aixecar el backend
├── Caddyfile # HTTPS i proxy cap a l'api (i la web en producció)
│
├── docs/
│ ├── requeriments.md
│ ├── arquitectura.md
│ └── presentacio/
│
├── db/
│ ├── postgres/
│ │ └── init.sql # Esquema (ja fet)
│ └── redis/
│ ├── redis.conf # AOF activat, maxmemory
│ └── KEYS.md # Totes les claus i el seu tipus
│
├── ingest/ # Python: dades d'entrada (ja començat)
│ ├── Dockerfile
│ ├── load_gtfs.py # Horari oficial → Postgres
│ ├── collector.py # Feed Renfe → stream:feed
│ ├── workers/
│ │ ├── live.py # Estat en directe (Hash, GEO)
│ │ ├── history.py # Històric → Redis Time Series
│ │ ├── reputation.py # Valida reports i puntua
│ │ └── notifier.py # Pub/Sub
│ └── common/
│ ├── config.py
│ └── streams.py # Bucle de consumer groups reutilitzable
│
├── api/ # Python: FastAPI
│ ├── Dockerfile
│ ├── app/
│ │ ├── main.py
│ │ ├── routers/ # auth, stations, trips, tickets, reports, map, ws
│ │ ├── services/ # Matching de trens, reputació, previsió
│ │ ├── repositories/ # redis_repo.py, pg_repo.py (SQL a mà)
│ │ └── schemas/ # Models Pydantic d'entrada i sortida
│ └── tests/
│
└── scripts/
├── replay_day.py # Reprodueix un dia gravat (demo)
└── seed_demo.py # Usuaris i reports de prova
```

### Repositori 2: onpara-web

Conté només la PWA. No sap res de Redis ni de Postgres: parla només amb l'API per REST i WebSocket.

```text
onpara-web/
├── README.md # Com arrencar-la en local contra el backend
├── .env.example # VITE_API_URL, VITE_WS_URL
├── Dockerfile # Build estàtic servit per Caddy o Nginx
├── package.json
├── vite.config.ts # vite-plugin-pwa + proxy a l'api en desenvolupament
├── public/
│ ├── manifest.webmanifest
│ └── icons/
└── src/
├── main.tsx
├── pages/ # Inici, AfegirTrajecte, Tren, Reportar, Mapa, Cartera, Perfil
├── components/
├── hooks/ # useTrainLive (WebSocket), useGeolocation
├── api/
│ ├── client.ts # Crides a l'API
│ └── types.ts # Generat de l'OpenAPI del backend
└── styles/
```

### Com es connecten els dos repositoris

- **Contracte únic: l'OpenAPI.** FastAPI publica l'esquema a /openapi.json; el frontend en genera els tipus amb openapi-typescript (npm run gen:api). Si el backend canvia un camp, el frontend ho veu en compilar.

- **Desenvolupament:** cada repositori s'arrenca per separat. El backend amb docker compose up (API a localhost:8000) i el frontend amb npm run dev, que fa proxy de /api i /ws cap al backend.

- **CORS:** l'API només accepta l'origen del frontend, configurat a .env (CORS_ORIGINS).

- **Demo i producció:** es clònen els dos repositoris un al costat de l'altre i el docker-compose.yml del backend construeix la web amb build: ../onpara-web, de manera que una sola comanda ho aixeca tot amb HTTPS.

- **Versions:** quan es fa una entrega o la demo, s'etiqueten els dos repositoris amb la mateixa versió (v1.0).

**Decisions de l'estructura:**

- **ingest/ i api/ separats dins el backend:** el recol·lector ha de funcionar sempre, encara que l'API estigui caiguda o en desenvolupament.

- **repositories/ separa Redis i Postgres:** a la presentació es pot ensenyar redis_repo.py amb totes les comandes de Redis juntes.

- **SQL a mà amb psycopg, sense ORM:** en una assignatura de bases de dades queda millor que les consultes es vegin.

- **El frontend no toca mai les bases de dades:** tot passa per l'API, i així la persona de la PWA pot treballar sense aixecar Redis ni Postgres, contra un backend desplegat.

## 5. Llibreries i repartiment de feina

| Àmbit    | Llibreries                                                                                                                 |
|----------|----------------------------------------------------------------------------------------------------------------------------|
| Backend  | fastapi, uvicorn, redis (redis-py), psycopg[binary], pydantic, pyjwt, argon2-cffi (contrasenyes), gtfs-realtime-bindings |
| Frontend | react, react-router, react-leaflet, vite-plugin-pwa, @tanstack/react-query                                                 |

| Persona | Repositori i carpeta                                 | Responsabilitat                                     |
|---------|------------------------------------------------------|-----------------------------------------------------|
| 1       | onpara-backend → ingest/                             | Recol·lector, Redis Streams i estat en directe      |
| 2       | onpara-backend → ingest/workers/ + api/app/services/ | Històric amb Time Series, estadístiques i reputació |
| 3       | onpara-backend → api/                                | Autenticació, trajectes, reports i WebSockets       |
| 4       | onpara-web                                           | PWA, pantalles i mapa                               |

Tothom prepara una part de la presentació teòrica de Redis, tal com demana l'enunciat.
