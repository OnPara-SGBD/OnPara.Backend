# Claus de Redis

Totes les claus que fa servir OnPara, qui les escriu i quins camps tenen. Això és el **contracte entre blocs**: cada bloc pot llegir les claus dels altres confiant en aquest format, encara que el bloc que les escriu no estigui fet (mentrestant, `scripts/seed_demo.py` les omple amb dades de prova).

**Si canvies un camp o afegeixes una clau, apunta-ho aquí i avisa el grup.**

`{trip_id}` és l'identificador del tren (el mateix a l'horari de PostgreSQL i al feed de Renfe); `{user_id}` és l'`id` de la taula `users`. Les dates van en ISO 8601 i UTC (`2026-11-03T07:45:20Z`).

## Resum

| Clau | Tipus | L'escriu | La llegeixen | Caduca |
|---|---|---|---|---|
| `stream:feed` | Stream | Bloc 1 (`collector.py`) | Workers dels blocs 1, 3 i 4 | No, `MAXLEN ~ 100000` |
| `stream:reports` | Stream | Bloc 3 (API) | Worker de reputació (bloc 4) | No, `MAXLEN ~ 100000` |
| `train:{trip_id}` | Hash | Bloc 1 (`workers/live.py`) | Blocs 2, 3 i 4 (previsió de retard) | 2 h, es renova a cada actualització |
| `trains:geo` | GEO | Bloc 1 (`workers/live.py`) | Bloc 1 (mapa), bloc 3 (GPS) | Se'n treu el tren quan acaba |
| `trip:{trip_id}:reports` | Sorted Set | Bloc 3 | Bloc 3, bloc 4, bloc 2 (només `ZCOUNT`, per a l'avís de la cartera) | 6 h |
| `incident:{report_id}` | Hash | Bloc 3 | Blocs 3 i 4 | 6 h |
| `trip:{trip_id}:riders` | Set | Bloc 3 | Bloc 3 | 6 h |
| `ratelimit:{user_id}` | String | Bloc 3 | Bloc 3 | 10 min |
| `rep:ranking` | Sorted Set | Bloc 4 | Blocs 3 i 4 | No |
| `rep:pending` | Sorted Set | Bloc 4 (`workers/reputation.py`) | Bloc 4 | No, se'n treu cada report quan es decideix (o quan un admin l'elimina) |
| `ingest:heartbeat` | String | Bloc 1 (`collector.py`) | Qualsevol, per veure que la ingesta va | 90 s |
| `trains:seen` | Set | Bloc 1 (`collector.py`) | Bloc 1 (`collector.py`) | No, es substitueix a cada lectura |
| `alerts:seen` | Set | Bloc 1 (`collector.py`) | Bloc 1 (`collector.py`) | 1 dia |
| `cache:map:lines:{versió}` | String (JSON) | Bloc 1 (`GET /map/lines`, la primera vegada) | Bloc 1 | 24 h |
| Time Series de retards | Time Series | Bloc 4 (`workers/history.py`) | Bloc 4 | Ho decideix el bloc 4 |
| `station:{stop_id}` | Hash | Bloc 2 (`load_gtfs.py`, `seed_demo.py`) | Bloc 2 (índex `idx:stations`) | No (és una còpia de `stations`) |
| `idx:stations` | Índex de Redis Search | Bloc 2 (`load_gtfs.py` o l'API, si no existeix) | Bloc 2 (`GET /stations`) | No |
| `horari:versio` | String | Bloc 2 (`load_gtfs.py`) | Bloc 2 | No |
| `user:{user_id}:searches` | Sorted Set | Bloc 2 (`GET /trips`) | Bloc 2 (`GET /trips/recent`) | 30 dies sense consultar res |
| `stations:popular` | Sorted Set | Bloc 2 (`GET /trips`) | Bloc 2 (`GET /stations/popular`) | No |
| `user:{user_id}:counted:{origen}>{destí}` | String | Bloc 2 (`GET /trips`) | Bloc 2 | 6 h |
| `cache:trips:{versió}:{origen}:{destí}:{dia}` | String (JSON) | Bloc 2 (`GET /trips`, la primera vegada) | Bloc 2 | 6 h |
| `reminders:due` | Sorted Set | Bloc 2 (API, en guardar un tren a la cartera) | Bloc 2 (`workers/reminders.py`) | No, se'n treu cada avís quan s'envia |
| `avisos:{user_id}` | List | Bloc 2 (`workers/reminders.py`) | Bloc 2 (`GET /avisos`) | 2 dies |
| Canal `user:{user_id}:avisos` | Pub/Sub | Bloc 2 (`workers/reminders.py`) | Bloc 2 (WebSocket `/ws/avisos`) | — |
| `user:{user_id}:habituals:{dia}` | String | Bloc 2 (`app.jobs.habituals` i la Cartera) | Bloc 2 | 36 h |
| `user:{user_id}:scans` | String | Bloc 2 (`POST /tickets/scan`) | Bloc 2 | 1 h |
| `capo:bench` | Sorted Set | Bloc 4 (pantalla "Sota el capó") | Bloc 4 | Només dura la comparació amb PostgreSQL |
| `ts:delay:{trip_id}` | Time Series | Bloc 4 (`workers/history.py`) | Bloc 4 (estadístiques, rànquing de trens amb `TS.MRANGE`, previsió) | Retenció de 90 dies |

## Detall de cada clau

### `train:{trip_id}` · Hash · estat en directe d'un tren

| Camp | Exemple | Què és |
|---|---|---|
| `trip_id` | `demo-R11-0805` | Identificador del tren |
| `route` | `R11` | Línia (`routes.short_name`) |
| `status` | `en_curs` | `programat`, `en_curs`, `cancellat` o `finalitzat` (RF-13) |
| `delay_s` | `420` | Retard oficial en segons; negatiu si va avançat (RF-11) |
| `next_stop_id` | `demo-caldes` | Propera parada (`stations.stop_id`) |
| `next_stop_name` | `Caldes de Malavella` | Nom de la propera parada, per no haver de consultar PostgreSQL |
| `lat`, `lon` | `41.8650`, `2.8120` | Última posició coneguda |
| `heading` | `215` | Cap on va, en graus (0 = nord, 90 = est). El calcula `live`: cap a la propera parada si és a més de 300 m; si no, cap on s'ha mogut des de la posició anterior |
| `stop_status` | `aturat` | El `current_status` de Renfe: `aturat` (STOPPED_AT), `arribant` (INCOMING_AT) o `en_cami` (IN_TRANSIT_TO). La parada de la posició de Renfe és sempre l'última per on ha passat; la propera és la del retard |
| `speed_kmh` | `86` | Velocitat, si Renfe la dona (si no, camp absent) |
| `updated_at` | `2026-11-03T07:45:20Z` | Quan va arribar la dada de Renfe (RF-15: "fa 20 s") |

### `trains:geo` · GEO

Membre `trip_id`, amb la posició del tren. Serveix per al mapa i per comprovar si un viatger és a menys de 200 m del tren (RF-17): `GEOSEARCH trains:geo FROMLONLAT <lon> <lat> BYRADIUS 200 m`.

### `stream:feed` · Stream · un event per tren i lectura del feed

| Camp | Exemple | Què és |
|---|---|---|
| `type` | `trip_update` | `trip_update`, `vehicle_position` o `alert` |
| `trip_id` | `demo-R11-0805` | Tren afectat (buit en un `alert` de línia) |
| `route` | `R11` | Línia |
| `delay_s` | `420` | Només a `trip_update` (absent si el tren s'ha cancel·lat o ha acabat) |
| `stop_id` | `demo-caldes` | Parada a què es refereix el retard o la posició |
| `next_stop_id` | `demo-caldes` | Només a `trip_update`: la propera parada del tren, combinant els dos feeds de Renfe |
| `lat`, `lon` | `41.8650`, `2.8120` | Només a `vehicle_position` |
| `current_status` | `STOPPED_AT` | Només a `vehicle_position`: `STOPPED_AT` (aturat a `stop_id`), `INCOMING_AT` o `IN_TRANSIT_TO` (hi va) |
| `status` | `en_curs` | Mateixos valors que a `train:{trip_id}`. `finalitzat` quan el tren desapareix del feed de Renfe i, segons l'horari, ja és a menys de 10 min del final |
| `alert_id` | `AVISO_530134` | Només a `alert` |
| `text` | `Obres entre Sils i Maçanet` | Només a `alert` (en català si Renfe el dona) |
| `ts` | `2026-11-03T07:45:20Z` | Hora de la dada de Renfe |

El recol·lector llegeix Renfe cada 30 s i hi escriu, per cada tren de Rodalies (`trip_id` que comença per `51`; els tres caràcters següents, com `36J`, són la versió de l'horari i canvien quan Renfe en publica un de nou), un `trip_update` i, si en té la posició, un `vehicle_position`. Cada avís nou de les línies de Catalunya s'hi escriu un sol cop, un per línia.

Els consumer groups que el llegeixen: `live` (bloc 1), `notifier` (bloc 3) i `history` (bloc 4).

### `trains:seen` · Set · trens de l'última lectura

Membres `trip_id` dels trens de Rodalies que hi havia a l'última lectura de Renfe. A cada volta el recol·lector escriu els d'ara a una clau temporal i fa `SDIFF trains:seen <temporal>`: els que hi eren i ja no hi són. Després, `RENAME` de la temporal a `trains:seen`. Tot en una transacció. Dels desapareguts, només han acabat (i se n'envia un `trip_update` amb `status` `finalitzat`) els que, segons l'horari de PostgreSQL i l'últim retard, ja són a menys de 10 min de l'última parada: Renfe deixa de publicar alguns trens fins a mitja hora abans d'arribar, o els treu uns minuts i els torna a posar. Els altres es tornen a afegir a `trains:seen` (SADD) i es tornen a mirar a la volta següent.

### `alerts:seen` · Set · avisos de Renfe ja enviats

Membres = id de cada avís de Renfe (`AVISO_530134`). `SADD` retorna 1 només la primera vegada: així cada avís entra a `stream:feed` un sol cop, encara que Renfe el repeteixi a cada lectura.

### `cache:map:lines:{versió}` · String · recorreguts de les línies per al mapa

JSON amb el recorregut simplificat de cada línia (`GET /map/lines`). Surt de les taules `routes`, `trips` i `shapes`; com que només canvia quan Renfe publica un horari nou, es guarda amb `SET ... EX 86400`. `{versió}` són els 12 primers caràcters de `horari:versio`.

### `stream:reports` · Stream · un event per report nou

| Camp | Exemple | Què és |
|---|---|---|
| `report_id` | `12` | `reports.id` a PostgreSQL |
| `trip_id` | `demo-R11-0805` | Tren |
| `user_id` | `3` | Qui l'ha fet |
| `category` | `retard` | Mateixos valors que `reports.category` |
| `observed_delay_min` | `9` | Només si l'ha posat |
| `gps_verified` | `1` | `1` o `0` |
| `ts` | `2026-11-03T07:46:02Z` | Quan s'ha fet |

El llegeix el worker de reputació amb el consumer group `reputation`.

### `trip:{trip_id}:reports` · Sorted Set

Membre `report_id`, puntuació = hora del report en mil·lisegons Unix. `ZRANGE ... REV` dona els reports més nous primer. El detall de cada report és a `incident:{report_id}`.

### `incident:{report_id}` · Hash · un report en directe

| Camp | Exemple | Què és |
|---|---|---|
| `report_id` | `12` | `reports.id` |
| `trip_id` | `demo-R11-0805` | Tren |
| `user_id` | `3` | Qui l'ha fet |
| `alias` | `jordi` | `users.username`, el que es mostra (RNF-12) |
| `category` | `ple` | Categoria (RF-18) |
| `observed_delay_min` | `9` | Opcional (RF-19) |
| `comment` | `A partir de Sils` | Opcional, màxim 140 caràcters (RF-19) |
| `gps_verified` | `1` | `1` o `0` (RF-26) |
| `status` | `per_confirmar` | `per_confirmar`, `fiable` (RF-27), `descartat` (els posa el worker de reputació) o `eliminat` (un admin, RF-41) |
| `confirmations` | `4` | Vots +1 |
| `denials` | `0` | Vots −1 |
| `created_at` | `2026-11-03T07:46:02Z` | Quan s'ha fet |

### `trip:{trip_id}:riders` · Set

Membres `user_id` dels viatgers que han fet check-in al tren (RF-16).

### `ratelimit:{user_id}` · String

Comptador de reports en els darrers 10 minuts: `INCR` i, si val 1, `EXPIRE ... 600` (RF-22). El límit exacte el decideix el bloc 3.

### `rep:ranking` · Sorted Set

Membre `user_id`, puntuació = reputació actual entre 0 i 1. Un usuari nou val 0,5 (RF-23). L'actualitza el worker de reputació cada cop que decideix un report. És una còpia ràpida: la història completa és a la taula `reputation_events` de PostgreSQL, i si aquí falta un usuari o hi ha un valor fora de 0–1, `GET /profile` el recalcula i el corregeix.

### `rep:pending` · Sorted Set · reports per comprovar

Membre `report_id`, puntuació = quan s'ha de comprovar (ms Unix): l'hora del report més 10 minuts si Renfe ho pot confirmar (retard, puntual, cancel·lat) o més 30 segons si depèn dels vots. Cada 5 segons el worker agafa els que ja toquen (`ZRANGEBYSCORE rep:pending -inf <ara>`). Si un encara no es pot decidir, li posa la puntuació d'aquí a 30 segons (`ZADD ... XX`) i hi torna aleshores, fins que passen 30 minuts. Quan se'n decideix un, es treu amb `ZREM` (si hi hagués dos workers, només el que el treu l'aplica).

### `ingest:heartbeat` · String

Hora de l'última volta del recol·lector.

### `station:{stop_id}` · Hash · una estació per a la cerca

Còpia de la taula `stations` de PostgreSQL (que és la font de veritat) per poder-la buscar amb Redis Search. Si es perd, `load_gtfs.py --nomes-index` la refà.

| Camp | Exemple | Què és |
|---|---|---|
| `stop_id` | `71801` | `stations.stop_id` |
| `name` | `Barcelona-Sants` | Nom oficial, el que es mostra |
| `search` | `barcelona sants barna bcn` | Nom en minúscules i sense accents, més els àlies populars ("Barna"). És on es busca |
| `lines` | `R1,R11,R2` | Línies que hi paren |
| `loc` | `2.1410,41.3798` | `lon,lat`, per buscar estacions a prop |

### `idx:stations` · índex de Redis Search (RF-04)

`FT.CREATE idx:stations ON HASH PREFIX 1 station: STOPWORDS 0 SCHEMA search TEXT NOSTEM name TEXT NOSTEM WEIGHT 2 lines TAG loc GEO`. S'actualitza sol cada cop que s'escriu un `station:*`. La cerca tolera errors combinant prefixos i distància de Levenshtein per a cada paraula: `girona` → `(girona*|%girona%)`.

### `horari:versio` · String

SHA-256 del darrer fitxer GTFS de Renfe carregat. Si el fitxer d'avui és igual, `load_gtfs.py` no el torna a carregar.

### `user:{user_id}:searches` · Sorted Set · trajectes consultats (RF-10)

Membre `{origen}>{destinació}` (dos `stop_id`, p. ex. `79300>71801`), puntuació = hora de la consulta en mil·lisegons Unix. Cada `GET /trips` fa `ZADD` i `ZREMRANGEBYRANK` per quedar-se només els 5 més nous. És la secció "Trajectes que consultes" de la Cartera: no cal que durin, per això són a Redis i no a PostgreSQL.

### `stations:popular` · Sorted Set · estacions més buscades (RF-04)

Membre `stop_id`, puntuació = quantes vegades s'ha buscat com a origen o destinació. Cada cerca d'un usuari amb sessió fa `ZINCRBY` a les dues estacions; `GET /stations/popular` fa `ZREVRANGE ... WITHSCORES` i agafa el nom de cada estació de `station:{stop_id}` (`HMGET`, en un pipeline). Surten al camp d'estació quan encara no s'ha escrit res.

### `user:{user_id}:counted:{origen}>{destí}` · String · per comptar cada cerca un sol cop

La pantalla torna a demanar els trens cada 30 s. `SET ... NX EX 21600`: només si la clau no existia es fa el `ZINCRBY` de `stations:popular`, així una mateixa cerca compta un cop cada 6 hores.

### `cache:trips:{versió}:{origen}:{destí}:{dia}` · String · memòria cau de l'horari (cache-aside)

Tots els trens d'un dia entre dues estacions, en JSON (`[[trip_id, dia, línia, color, destinació, sortida_s, arribada_s], ...]`). La consulta a PostgreSQL fa un JOIN de `stop_times` amb ella mateixa i el calendari; com que l'horari d'un dia no canvia, la primera vegada es guarda aquí amb `SET ... EX 21600` i les següents (qualsevol hora, qualsevol usuari) és un `GET`. El filtre per hora es fa a l'API sobre aquesta llista. El retard en directe no hi és mai: es llegeix de `train:{trip_id}` cada vegada.

`{versió}` són els 12 primers caràcters de `horari:versio`: quan Renfe publica un horari nou, les claus canvien soles i les velles caduquen. `seed_demo.py` esborra les dels trens de prova. `GET /trips` diu d'on ha llegit l'horari a les capçaleres `X-Horari-Font` i `Server-Timing`, i `GET /trips/bench` compara les dues vies.

### `reminders:due` · Sorted Set · cua d'avisos abans de sortir (RF-07)

Membre = `tickets.id`, puntuació = quan s'ha d'avisar, en mil·lisegons Unix. L'API hi fa `ZADD` cada cop que es guarda un tren a la cartera (a mà, escanejat o per un trajecte habitual): 15 minuts abans de sortir, o els que hagi triat l'usuari a l'habitual. Si es treu el bitllet de la cartera, `ZREM`.

El worker `ingest/workers/reminders.py` fa cada 5 s `ZRANGEBYSCORE reminders:due -inf <ara> LIMIT 0 50` i, per cada membre, `ZREM`: només qui el treu (resposta 1) l'envia, així cap avís surt dues vegades encara que hi hagi dos workers. És el patró de "cua de tasques programades" amb un Sorted Set.

### `avisos:{user_id}` · List · els últims avisos enviats

JSON de cada avís (`id`, `ticket_id`, `trip_id`, `title`, `body`, `tone`, `created_at`), el més nou primer: `LPUSH` + `LTRIM 0 19` + `EXPIRE` de 2 dies. `GET /avisos` en dona els 10 primers (per si l'app no estava oberta quan va arribar).

### Canal `user:{user_id}:avisos` · Pub/Sub

El mateix JSON, publicat al moment amb `PUBLISH`. El WebSocket `/ws/avisos?token=...` de l'API hi fa `SUBSCRIBE` i el reenvia a l'app, que el mostra a dalt de l'Inici i de la Cartera (i com a notificació del navegador, si l'usuari ho permet).

### `user:{user_id}:habituals:{dia}` · String · avui ja s'han posat els habituals a la cartera (RF-07)

El job `app.jobs.habituals` (cada 10 min) i la Cartera (cada 30 s) posen a la cartera el tren d'avui i de demà de cada habitual. La primera vegada del dia ho fan de debò i deixen aquesta marca (`SET ... EX 129600`); les altres només fan `EXISTS` i no toquen PostgreSQL. Quan l'usuari crea o canvia un habitual es fa igualment, sense mirar la marca.

### `user:{user_id}:scans` · String · límit de l'escàner (RF-08)

`INCR` a cada foto i `EXPIRE ... 3600 NX` (el compte comença amb la primera i no es renova). A partir de la 11a en una hora, `POST /tickets/scan` respon 429: Tesseract tarda uns segons per foto.

### Estacions a prop (RF-04): sense clau pròpia

`GET /stations/near` fa servir el camp GEO `loc` de l'índex `idx:stations`: `FT.AGGREGATE idx:stations "@loc:[lon lat 15 km]" LOAD 4 @stop_id @name @lines @loc APPLY "geodistance(@loc, lon, lat)" AS dist SORTBY 2 @dist ASC LIMIT 0 10`.

### `ts:delay:{trip_id}` · Time Series · històric de retards d'un tren (RF-37)

- **Cada mostra:** timestamp = hora de la dada de Renfe (ms), valor = retard en segons.
- **En crear-la** (ho fa el primer `TS.ADD`): `RETENTION` de 90 dies, `DUPLICATE_POLICY last` i etiquetes `kind=delay`, `trip={trip_id}`, `route={R11}`. Amb les etiquetes es poden llegir tots els trens d'una línia de cop: `TS.MRANGE - + FILTER kind=delay route=R11`.
- **Per llegir-la:** `TS.RANGE ts:delay:{trip_id} <des de> <fins a> AGGREGATION max 3600000` dona el retard màxim de cada hora, i l'API ho agrupa per dia (`GET /trains/{trip_id}/stats`). Es fa per hores i no per dies perquè les hores coincideixen amb les d'aquí tant a l'hivern com a l'estiu.
- A PostgreSQL, `stop_delays` guarda a més l'últim retard de cada tren per dia i parada.

## Canals de Pub/Sub

Els missatges són JSON amb un camp `type`.

| Canal | L'escriu | Missatges |
|---|---|---|
| `trip:{trip_id}` | Blocs 3 i 4 (el worker de reputació i la moderació hi envien `vots` amb el `status` nou) | `{"type": "estat", "train": {...camps de train:{trip_id}...}}`, `{"type": "report", "report": {...camps d'incident:{report_id}...}}`, `{"type": "vots", "report_id": 12, "confirmations": 4, "denials": 0, "status": "fiable"}` |
| `trains:all` | Bloc 1 (`workers/live.py`, només quan canvia alguna cosa del tren) | `{"type": "estat", "train": {...camps de train:{trip_id}...}}`. El WebSocket `/ws/map` de l'API el reenvia al mapa |
