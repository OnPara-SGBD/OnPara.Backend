# OnPara · Backend

Backend d'**OnPara**, la PWA que diu als viatgers de Rodalies el retard real del seu tren combinant les dades obertes de Renfe amb els reports dels passatgers. Treball de l'assignatura de Sistemes de Gestió de Bases de Dades.

Aquí hi ha les bases de dades (Redis 8 i PostgreSQL 17), la ingesta de dades de Renfe i l'API. L'app web és al repositori [OnPara.Frontend](https://github.com/OnPara-SGBD/OnPara.Frontend).

- Requeriments del projecte: [docs/requeriments.md](docs/requeriments.md)
- Stack i estructura: [docs/estructura.md](docs/estructura.md)
- Claus de Redis: [db/redis/KEYS.md](db/redis/KEYS.md)
- Taules de PostgreSQL: [db/postgres/init.sql](db/postgres/init.sql)
- Desplegar la demo en un servidor (Azure, HTTPS) i com hi portem els canvis: [deploy/README.md](deploy/README.md)

## Què s'engega

| Servei | Què és | Adreça |
|---|---|---|
| `redis` | Redis 8, l'SGBD principal | `localhost:6379` |
| `postgres` | PostgreSQL 17, dades que han de durar | `localhost:5432` |
| `api` | API en Python (FastAPI) | http://localhost:8000 |
| `ingest` | Recol·lector del feed de Renfe i workers | (no té adreça) |
| `horari` | Carrega l'horari oficial de Renfe en engegar i cada matí | (no té adreça) |
| `history` | Worker del bloc 4: guarda l'històric de retards a Redis Time Series | (no té adreça) |
| `reputation` | Worker del bloc 4: comprova els reports i actualitza la reputació | (no té adreça) |
| `redisinsight` | Per mirar què hi ha dins de Redis | http://localhost:5540 |
| `pgadmin` | Per mirar les taules de PostgreSQL | http://localhost:5050 |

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

Després, en una altra finestra, carrega les [dades de prova](#dades-de-prova):

```
docker compose exec api python scripts/seed_demo.py
```

## Ordres útils

| Ordre | Què fa |
|---|---|
| `docker compose up` | Engega-ho tot (i mostra els logs) |
| `docker compose up -d` | Engega-ho tot en segon pla |
| `docker compose down` | Atura-ho tot (les dades es conserven) |
| `docker compose down -v` | Atura-ho i **esborra les dades** (torna a executar `init.sql`) |
| `docker compose up --build` | Torna a construir les imatges (després de canviar un `requirements.txt`) |
| `docker compose logs -f api` | Mira els logs d'un servei (`api`, `ingest`...) |
| `docker compose restart ingest` | Reinicia la ingesta després de canviar-ne el codi (o `history` / `reputation` si és un worker del bloc 4) |
| `docker compose exec redis redis-cli` | Obre la consola de Redis |
| `docker compose exec postgres psql -U onpara` | Obre la consola de PostgreSQL |
| `docker compose exec api pytest` | Executa les proves de l'API |
| `docker compose exec reputation pytest` | Executa les proves dels workers (`ingest/tests`) |
| `docker compose exec api python scripts/seed_demo.py` | Crea (o refà) les dades de prova |

L'API es reinicia sola quan guardes un fitxer de `api/`. La ingesta no: cal `docker compose restart ingest`.

## Dades de prova

Perquè cada bloc pugui treballar sense esperar els altres, hi ha un script que omple les bases amb dades inventades, amb el mateix format que tindran les reals (vegeu [db/redis/KEYS.md](db/redis/KEYS.md)):

```
docker compose exec api python scripts/seed_demo.py
```

Crea una línia R11 de Girona a Barcelona-Sants amb 6 trens (el `demo-R11-0805` porta 7 minuts de retard i el `demo-R11-0905` està cancel·lat), 5 usuaris (`demo`, `jordi`, `marta`, `pau` i `admin`, tots amb la contrasenya `onpara123`), trajectes a la cartera de `demo`, check-ins, reports i un historial de reputació (`demo` té 48 reports comprovats, 40 encerts i reputació 0,82, com al disseny). Totes les dades porten el prefix `demo-`.

- Es pot executar tants cops com vulguis: esborra les dades de prova anteriors i les torna a crear.
- L'estat en directe dels trens caduca al cap de 2 hores, com el real. Si desapareix, torna-la a executar.
- Per esborrar-les: `docker compose exec api python scripts/seed_demo.py --esborrar`.

## Horari de Renfe (bloc 2)

El servei `horari` baixa l'horari oficial de Rodalies (el GTFS de Renfe Cercanías, línies del nucli 51) i el carrega a PostgreSQL (`stations`, `routes`, `trips`, `stop_times`...) i a l'índex d'estacions de Redis Search. Ho fa en engegar i després cada dia a les 5 del matí, perquè Renfe publica un fitxer nou cada dia. Si el fitxer no ha canviat, no fa res. La primera càrrega tarda menys d'un minut.

- Carregar-lo a mà: `docker compose run --rm ingest python load_gtfs.py --forcar`
- Només refer l'índex de Redis Search a partir de PostgreSQL: `docker compose run --rm ingest python load_gtfs.py --nomes-index`
- La càrrega no toca les dades de prova (`demo-`) ni la cartera, els reports o els check-ins dels usuaris.

Endpoints del bloc:

- `GET /stations?q=girona`: cerca d'estacions amb Redis Search, tolerant a errors i a àlies ("Barna Sants").
- `GET /trips?from=79300&to=71801`: trens que fan el trajecte a partir d'ara (o tot un dia amb `&date=`), cadascun amb el retard en directe de `train:{trip_id}`. Si hi ha usuari, el trajecte es recorda a `user:{id}:searches`.
- `GET /trips/recent`: els últims trajectes consultats, amb el proper tren de cadascun.
- `GET /tickets`, `POST /tickets` i `DELETE /tickets/{id}`: la cartera. `when` diu si és el tren d'`avui`, un de `proper` o un d'`anterior`; els anteriors porten el retard amb què van arribar (`final_delay_s`, de `stop_delays`).

## Usuaris i sessió (bloc 4)

- `POST /auth/register` crea un compte i `POST /auth/login` hi entra. Tots dos tornen un token que l'app envia a cada petició (`Authorization: Bearer <token>`). Les contrasenyes es guarden xifrades amb Argon2 i cada usuari nou comença amb reputació 0,5 a `rep:ranking`.
- Als endpoints, `Depends(current_user)` dona l'usuari de la sessió (vegeu `api/app/auth.py`).
- `GET /profile` dona el perfil de qui ha iniciat la sessió: la reputació i la posició al rànquing (de `rep:ranking`, amb `ZSCORE`, `ZREVRANK` i `ZCARD`), el nivell, les estadístiques i els darrers moviments (de PostgreSQL).
- `GET /trains/{trip_id}/stats?weekday=3` dona la puntualitat d'un tren a partir de les Time Series `ts:delay:{trip_id}`: el retard màxim dels últims 8 dijous (o el dia que es demani), quin percentatge de dies arriba tard (5 min o més) i el resum de cada dia de la setmana. L'històric l'omple el worker `history` (`ingest/workers/history.py`), que llegeix `stream:feed` amb el consumer group `history`.
- **Com es comprova un report** (RF-24 a RF-27): el worker `reputation` (`ingest/workers/reputation.py`) llegeix `stream:reports` amb el consumer group `reputation` i apunta cada report a la cua `rep:pending`.
  - *Retard, puntual i cancel·lat*: 10 minuts després (`REPUTATION_VERIFY_AFTER_S`) els compara amb el que diu Renfe (`ts:delay:{trip_id}` o, si no n'hi ha, `train:{trip_id}`). Un retard és encert si Renfe en marca 5 min o més i el número s'hi acosta.
  - *La resta* (ple, aturat, sense clima, incidència), o si Renfe no en té dades: decideixen els vots. Cada vot pesa la reputació de qui vota, i el doble si ha fet check-in al tren (RF-26). L'autor compta com un vot a favor. Amb 2 punts o més a favor (i el doble que en contra) és encert; amb 2 o més en contra, error. Si encara no es pot decidir, s'hi torna cada 30 segons, i si en 30 minuts (`REPUTATION_VOTES_WINDOW_S`) no hi ha prou vots, no compta.
  - En decidir-lo: escriu una fila a `reputation_events`, posa el report a `fiable` o `descartat` (a PostgreSQL i a `incident:{id}`), recalcula la reputació de l'autor i la guarda a `rep:ranking`, i avisa l'app pel canal `trip:{trip_id}`.
  - Per a la demo es poden escurçar els temps al `.env`, per exemple `REPUTATION_VERIFY_AFTER_S=15` i `REPUTATION_VOTES_WINDOW_S=40`, i fer `docker compose up -d reputation`.
- **Rànquings**: `GET /ranking/users` dona els viatgers amb més reputació (`ZREVRANGE rep:ranking ... WITHSCORES`, amb els noms de PostgreSQL) i la meva posició (RF-29). `GET /ranking/trains?days=30` dona els trens que arriben tard més sovint: llegeix totes les Time Series de cop amb `TS.MRANGE ... FILTER kind=delay` (o `route=R11`) i compta els dies amb 5 min o més (RF-40).
- **Previsió de retard** (RF-39): `GET /trains/{trip_id}/forecast` combina el retard de Renfe ara (`train:{trip_id}`, pes 3), els reports dels últims 30 minuts (`trip:{trip_id}:reports` i `incident:{id}`, cada un amb el pes de la reputació de l'autor, el doble amb GPS; fins a 2) i la mitjana dels mateixos dies de la setmana (Time Series, pes 1). Dona el retard previst, la probabilitat d'arribar tard i la confiança (alta si hi ha dada de Renfe).
- **Moderació** (RF-41, només usuaris amb `role = 'admin'`, com `admin` de les dades de prova): `GET /admin/reports`, `DELETE /admin/reports/{id}` (el report queda `eliminat` a PostgreSQL i a Redis, desapareix de l'app al moment i el worker ja no el comprova), `GET /admin/users?q=` i `POST`/`DELETE /admin/users/{id}/block`. Un usuari bloquejat no pot entrar, els seus tokens deixen de funcionar i surt de `rep:ranking`; si es desbloqueja, hi torna amb la reputació recalculada.
- **Nivells** (proposta, constants a `services/usuaris.py`): *nou* (menys de 5 reports comprovats), *poc fiable* (< 0,4), *mitjà*, *fiable* (≥ 0,75 i 10 comprovats; és l'etiqueta "Viatger fiable" de RF-27) i *molt fiable* (≥ 0,9 i 30 comprovats). El perfil també diu quants encerts seguits falten per pujar de nivell.
- Si a `rep:ranking` falta l'usuari o hi ha un valor fora de 0–1, es recalcula amb la fórmula (encerts + 1) / (reports comprovats + 2) a partir de `reputation_events` i es corregeix Redis.
- Mentre `AUTH_DEMO_FALLBACK` sigui `true` (per defecte), una petició **sense** token es tracta com si la fes l'usuari `demo`, perquè es puguin provar els endpoints sense fer login. A la demo s'ha de posar a `false` al `.env`.
- **L'app és tancada**: sense sessió, qualsevol pantalla porta a l'entrada (`/login`), on hi ha *Entra*, *Crea un compte*, *Continua amb Google* i *Prova-la amb el compte de demo* (`POST /auth/demo`, es pot treure amb `AUTH_DEMO_LOGIN=false`). La primera vegada de cada sessió del navegador hi arriba un tren animat. Per entrar mentre programeu: `demo` / `onpara123`.
- `GET /auth/providers` diu a l'app quines maneres d'entrar hi ha. El botó de Google només surt si el servidor té `GOOGLE_CLIENT_ID`.

### Entrar amb Google

L'app fa servir *Google Identity Services*: Google dona a l'app un token signat (ID token), l'API en comprova la signatura amb les claus públiques de Google i que sigui per a la nostra app, i crea o troba l'usuari. De Google només es guarda l'identificador (`users.google_sub`), ni el nom ni el correu: la primera vegada l'usuari tria el seu àlies (RNF-12). La columna es crea sola en bases de dades que ja existien.

Per activar-ho cal un Client ID (és públic, no és cap secret):

1. Entra a [Google Cloud Console](https://console.cloud.google.com/) amb un compte de Google i crea un projecte (per exemple, *OnPara*).
2. Ves a **Google Auth Platform** (o *APIs i serveis → Pantalla de consentiment d'OAuth*) i configura-la: nom de l'app *OnPara*, el teu correu de suport, tipus d'usuari **Extern**.
3. A **Públic** (*Audience*), mentre l'app estigui "en proves" només hi poden entrar els correus que afegeixis com a usuaris de prova: afegeix-hi els del grup. També la pots publicar: amb només el nom i el correu no cal que Google la revisi.
4. A **Clients**, crea un client de tipus **Aplicació web** i a *Orígens de JavaScript autoritzats* posa-hi `http://localhost:5173` i `http://localhost` (i, quan hi sigui, l'adreça del servidor de la demo). No cal cap URI de redirecció.
5. Copia el Client ID (acaba en `.apps.googleusercontent.com`) al `.env` del backend: `GOOGLE_CLIENT_ID=...` i fes `docker compose up -d api`.

## Sota el capó: Redis en directe per a la demo

Pantalla `/admin/redis` de l'app (Perfil → *Sota el capó*, entrant com a `admin` o amb el botó del compte de demo). És per projectar-la mentre algú fa servir l'app al mòbil:

- **El mapa**: qui parla amb Redis (API, recol·lector, workers) i una rajola per cada estructura de `db/redis/KEYS.md`, amb el tipus, el bloc i xifres en directe. Cada ordre encén la rajola i fa viatjar un punt des de qui l'envia. Tocant una rajola s'explica per què es fa servir aquella estructura.
- **Què està passant**: les ordres agrupades en el que ha passat a l'app («jordi avisa que el R11 va 8 min tard», «Algú busca trens de Girona a Sants»), amb els passos explicats sense paraules tècniques. Cada 30 s hi surt també la volta de Renfe i el que en fa cada worker («El mapa es posa al dia: 118 trens»). Si s'atura un worker, la rajola del stream diu quants missatges té per llegir, i en tornar els recupera.
- **Per què Redis**: la mateixa pregunta del rànquing a Redis i a PostgreSQL amb 10.000, 100.000 o 300.000 usuaris inventats (`capo:bench` i la taula `capo_bench`, que s'esborren en acabar).

Per dins: el WebSocket `/ws/redis` (administradors i compte de demo) fa servir l'ordre `MONITOR` de Redis, que retorna cada ordre que s'executa. `MONITOR` alenteix Redis, per això només funciona mentre la pantalla està oberta. Per veure els reports comprovats en segons i no en minuts, posa `REPUTATION_VERIFY_AFTER_S=15` i `REPUTATION_VOTES_WINDOW_S=40` al `.env`.

## Mirar les bases de dades

- **Redis:** obre http://localhost:5540. El primer cop RedisInsight et demana que acceptis les seves condicions. Després hauria d'aparèixer la base **OnPara**; si no hi és, afegeix-la amb host `redis` i port `6379`.
- **PostgreSQL:** obre http://localhost:5050 (pgAdmin). A l'esquerra, obre *Servers* → *OnPara*. El primer cop et demana la contrasenya: `onpara` (marca *Save Password* perquè no te la torni a demanar). Les taules són a *Databases* → *onpara* → *Schemas* → *public* → *Tables*: clic dret sobre una taula → *View/Edit Data* → *All Rows*. Per escriure consultes SQL: menú *Tools* → *Query Tool*.
- També t'hi pots connectar amb qualsevol altre client (DBeaver, l'extensió de VS Code...) a `localhost:5432`, usuari `onpara`, contrasenya `onpara`, base `onpara`.

## Estructura

```text
OnPara.Backend/
├── docker-compose.yml        # Tots els serveis
├── .env.example              # Valors que es poden canviar (opcional)
├── db/
│   ├── postgres/init.sql     # Esquema de PostgreSQL
│   └── redis/
│       ├── redis.conf        # AOF activat i límit de memòria
│       └── KEYS.md           # Contracte: totes les claus de Redis i els seus camps
├── ingest/                   # Python: dades d'entrada
│   ├── collector.py          # Feed de Renfe → stream:feed
│   ├── load_gtfs.py          # Horari oficial → PostgreSQL i Redis Search
│   ├── workers/              # live, history, reputation, notifier
│   └── common/               # Configuració i bucle de consumer groups
├── api/                      # Python: FastAPI
│   ├── app/
│   │   ├── main.py           # Punt d'entrada (ja hi ha els routers dels 4 blocs)
│   │   ├── auth.py           # current_user: qui fa la petició
│   │   ├── routers/          # Endpoints, un fitxer per bloc
│   │   ├── services/         # Lògica de negoci, un fitxer per bloc
│   │   ├── repositories/     # Redis i SQL, un fitxer per bloc + les connexions compartides
│   │   └── schemas/          # Models de dades d'entrada i sortida
│   └── tests/
├── scripts/seed_demo.py      # Dades de prova
└── docs/                     # Requeriments i estructura del projecte
```

Una petició passa sempre per **router → service → repository**. Cada bloc té els seus fitxers, així ningú no toca els dels altres i gairebé no hi ha conflictes:

| Bloc | Fitxers de l'API | Fitxers de la ingesta |
|---|---|---|
| 1 · Renfe en directe i mapa | `directe.py`, `directe_repo.py` | `collector.py`, `common/streams.py`, `workers/live.py` |
| 2 · Horaris, trajectes i cartera | `trajectes.py`, `trajectes_repo.py` | `load_gtfs.py` |
| 3 · Reports i temps real | `reports.py`, `reports_repo.py` | `workers/notifier.py` |
| 4 · Usuaris, reputació i històric | `usuaris.py`, `usuaris_repo.py`, `auth.py` | `workers/history.py`, `workers/reputation.py` |

`redis_repo.py` i `pg_repo.py` només tenen les connexions, que comparteixen tots els blocs.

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

## Què falta

Les tasques de cada bloc són al document de repartiment de tasques del grup. El desplegament de la demo amb Caddy i HTTPS (RT-08) ja és a [deploy/README.md](deploy/README.md): si afegiu un servei, una variable o una taula, mireu-ne l'apartat "Com treballem amb el servidor engegat".

## Problemes habituals

- **"port is already allocated"**: tens un altre programa fent servir aquell port (per exemple un PostgreSQL instal·lat al PC). Canvia el port de l'esquerra al `docker-compose.yml`, per exemple `"5433:5432"`.
- **He canviat `init.sql` i no es nota**: només s'executa amb la base buida. Fes `docker compose down -v` i torna-ho a engegar.
- **"Cannot connect to the Docker daemon"**: Docker Desktop no està obert.
