# Claus de Redis

Totes les claus que fa servir OnPara, amb el seu tipus. Si afegeixes una clau nova, apunta-la aquí perquè tothom sàpiga què hi ha a Redis.

`{trip_id}` és l'identificador del tren al feed de Renfe; `{user}` és l'id de l'usuari a PostgreSQL.

| Clau | Tipus | Què guarda | Caduca | Requeriment |
|---|---|---|---|---|
| `stream:feed` | Stream | Cua d'events del feed de Renfe (un per actualització de tren) | No, acotat amb `MAXLEN` | RD-01, RD-13 |
| `stream:reports` | Stream | Cua d'events dels reports dels viatgers | No, acotat amb `MAXLEN` | RD-01, RD-13 |
| `train:{trip_id}` | Hash | Estat actual del tren: retard, propera parada, cancel·lat, hora de l'última dada | Sí (TTL) | RD-03, RF-11, RF-15 |
| `trains:geo` | GEO | Posició de cada tren en circulació | Es neteja en acabar el recorregut | RD-04, RF-30, RF-17 |
| `trains:seen` | Set | Trens vistos al feed en la darrera lectura | Proposta | RD-03 |
| `trip:{trip_id}:reports` | Sorted Set | Reports recents del tren, ordenats per hora | Sí (TTL) | RD-06, RF-21 |
| `trip:{trip_id}:riders` | Set | Viatgers que han fet check-in al tren | Sí (TTL) | RF-16 |
| `incident:{id}` | Hash | Una incidència o report concret | Sí (TTL) | RD-06 |
| `rep:ranking` | Sorted Set | Reputació actual de cada usuari (puntuació = reputació) | No | RD-07, RF-29 |
| `ratelimit:{user}` | String (`INCR` + `EXPIRE`) | Reports fets en la finestra de temps actual | Sí | RD-08, RF-22 |
| `ingest:heartbeat` | String | Última vegada que el recol·lector ha fet una volta (esquelet) | 90 s | RNF-07 |

## Canals de Pub/Sub

| Canal | Què s'hi publica | Requeriment |
|---|---|---|
| `trip:{trip_id}` | Canvis d'un tren concret: retard, report fiable, cancel·lació | RD-05, RF-34 |
| `trains:all` | Canvis de qualsevol tren, per al mapa | RD-05, RF-30 |

## Consumer groups (proposta)

Cada worker llegeix els streams amb el seu propi consumer group, així se'n pot afegir un de nou sense tocar els altres (RNF-08). Els noms dels groups són una proposta: canvieu-los si cal.

| Group | Worker | Llegeix |
|---|---|---|
| `live` | `ingest/workers/live.py` | `stream:feed` |
| `history` | `ingest/workers/history.py` | `stream:feed` |
| `reputation` | `ingest/workers/reputation.py` | `stream:feed`, `stream:reports` |
| `notifier` | `ingest/workers/notifier.py` | `stream:feed`, `stream:reports` |

## Time Series (Redis 8)

Pendent de decidir el nom de les claus de l'històric de retards (RF-37, RF-38). Proposta: `ts:delay:{trip_id}`.
