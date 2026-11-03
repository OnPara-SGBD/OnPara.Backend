# OnPara — Requeriments del projecte

## 1. Visió general

OnPara és una PWA mòbil que diu als viatgers de Rodalies de Catalunya el retard real del seu tren i què s'hi trobaran, combinant les dades obertes de Renfe amb els reports dels passatgers.

**Problema.** Els horaris oficials no reflecteixen el retard real, i Renfe no explica què passa dins el tren (ple, aturat, sense clima). La informació dels viatgers està escampada en xarxes socials i no es pot saber qui és fiable.

**Objectiu de la versió 1.** Que un usuari indiqui el seu trajecte i rebi en temps real el retard oficial, els reports fiables d'altres viatgers i una previsió basada en l'històric.

**Abast de la versió 1.** Només trens de Rodalies de Catalunya. Busos i altres operadors queden fora (secció 8).

**Llegenda de prioritats (MoSCoW).** Must = imprescindible per a la demo. Should = important, es fa si hi ha temps. Could = desitjable. Won't = fora de la versió 1. Els requeriments marcats com a *Proposta* venen de la revisió crítica de la idea i l'equip els ha de validar.

## 2. Requisits de l'assignatura

L'enunciat de SGBD fixa set condicions que el projecte ha de complir; la presentació val el 30% de la nota.

| ID    | Requisit de l'enunciat                                                                                                                                                        | Com el complim                                                       |
|-------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------|
| AS-01 | Escollir i aprendre almenys un SGBD, idealment no relacional clàssic                                                                                                          | Redis com a SGBD principal. PostgreSQL només com a suport            |
| AS-02 | Cada grup tria un SGBD diferent (sorteig si hi ha empat)                                                                                                                      | Pla B si un altre grup tria Redis: MongoDB o InfluxDB (secció 8)     |
| AS-03 | Definir un MVP que encaixi amb la filosofia de l'SGBD                                                                                                                         | Dades efímeres, temps real, streams i Pub/Sub: el terreny de Redis   |
| AS-04 | Programar una versió 1, almenys 1 cas d'ús complet                                                                                                                            | Cas d'ús principal: seguir el meu tren en directe i reportar-hi      |
| AS-05 | Instal·lar la tecnologia (PC, Docker, núvol…)                                                                                                                                 | Docker Compose; desplegament en un servidor accessible per a la demo |
| AS-06 | Presentació de 45 min + 15 min de preguntes, en 3 parts: idea (amb maqueta), tecnologia (característiques, avantatges, inconvenients, encaix) i implementació amb demo en viu | Maqueta: el disseny de pantalles. Demo en viu: secció 9              |
| AS-07 | Equips de 4; tothom participa en idea, tecnologia, programació i presentació                                                                                                  | Repartiment de la secció 9; cadascú presenta una part                |

**Entregables abans de la presentació:**

- ☐ La presentació feta a classe

- ☐ Enllaç al codi a GitHub o similar

- ☐ (Opcional) Document amb detalls i decisions preses: aquest document en pot ser la base

## 3. Actors

Quatre actors interactuen amb el sistema: dos tipus d'usuari, un administrador i la font de dades de Renfe.

| Actor                  | Qui és                      | Què pot fer                                                                                             |
|------------------------|-----------------------------|---------------------------------------------------------------------------------------------------------|
| Visitant               | Usuari sense compte         | Consultar trens, retards, mapa i reports. No pot reportar ni votar                                      |
| Viatger registrat      | Usuari amb compte           | Tot l'anterior + guardar trajectes, fer check-in, reportar, confirmar o desmentir reports. Té reputació |
| Administrador          | Membre de l'equip           | Moderar reports, bloquejar usuaris, veure mètriques del sistema                                         |
| Renfe (sistema extern) | Feeds GTFS i GTFS-RT oberts | Proporciona horaris, retards, posicions i avisos oficials                                               |

## 4. Requeriments funcionals

El sistema té 42 requeriments funcionals en 9 mòduls; 24 són Must i defineixen l'MVP de la demo.

| ID    | Mòdul         | Requeriment                                                                                                                     | Prioritat |
|-------|---------------|---------------------------------------------------------------------------------------------------------------------------------|-----------|
| RF-01 | Compte        | L'usuari es pot registrar amb nom d'usuari i contrasenya                                                                        | Must      |
| RF-02 | Compte        | L'usuari pot iniciar i tancar sessió                                                                                            | Must      |
| RF-03 | Compte        | Un visitant pot consultar trens i reports sense compte                                                                          | Should    |
| RF-04 | Trajectes     | L'usuari tria origen i destinació amb cerca d'estacions tolerant a errors ("girona", "Barna Sants")                             | Must      |
| RF-05 | Trajectes     | El sistema mostra els trens que fan aquell trajecte a partir de l'hora actual i l'usuari en confirma un (enllaç amb el trip_id) | Must      |
| RF-06 | Trajectes     | L'usuari guarda els trajectes del dia a la seva cartera                                                                         | Must      |
| RF-07 | Trajectes     | L'usuari defineix trajectes habituals recurrents (línia, hora, dies de la setmana) (Proposta)                                   | Should    |
| RF-08 | Trajectes     | L'usuari escaneja un bitllet amb la càmera i el sistema detecta origen i destinació (OCR)                                       | Could     |
| RF-09 | Trajectes     | L'usuari veu els seus trajectes anteriors amb el retard final de cadascun                                                       | Should    |
| RF-10 | Trajectes     | L'usuari pot consultar qualsevol trajecte sense guardar-lo                                                                      | Must      |
| RF-11 | Temps real    | El sistema mostra el retard oficial del tren seguit, actualitzat com a màxim cada 30 s                                          | Must      |
| RF-12 | Temps real    | El sistema mostra les parades del tren amb hora programada i hora prevista                                                      | Must      |
| RF-13 | Temps real    | El sistema indica clarament quan un tren està cancel·lat                                                                        | Must      |
| RF-14 | Temps real    | El sistema mostra els avisos oficials de Renfe que afecten la línia                                                             | Should    |
| RF-15 | Temps real    | Cada dada mostra quan es va actualitzar ("fa 20 s")                                                                             | Must      |
| RF-16 | Reports       | L'usuari indica que ha pujat al tren (check-in)                                                                                 | Must      |
| RF-17 | Reports       | El sistema verifica el check-in si la posició GPS de l'usuari és a menys de 200 m del tren                                      | Should    |
| RF-18 | Reports       | L'usuari reporta amb categories ràpides: puntual, retard, ple, aturat, sense clima, incidència, cancel·lat                      | Must      |
| RF-19 | Reports       | El report pot incloure el retard observat i un comentari curt opcional                                                          | Should    |
| RF-20 | Reports       | L'usuari confirma o desmenteix reports d'altres viatgers del mateix tren                                                        | Must      |
| RF-21 | Reports       | Els reports caduquen sols quan el tren acaba el recorregut o al cap d'un temps màxim                                            | Must      |
| RF-22 | Reports       | El sistema limita el nombre de reports per usuari i per tren (antispam)                                                         | Must      |
| RF-23 | Reputació     | Cada usuari té una reputació = (encerts + 1) / (reports avaluats + 2); un usuari nou comença a 0,5                              | Must      |
| RF-24 | Reputació     | Els reports de retard es contrasten amb el feed oficial uns minuts després i sumen o resten punts                               | Must      |
| RF-25 | Reputació     | Els reports no verificables amb Renfe (ple, sense clima…) es validen per consens, ponderat per la reputació de qui confirma     | Must      |
| RF-26 | Reputació     | Un report amb check-in verificat pesa més que un sense                                                                          | Should    |
| RF-27 | Reputació     | Cada report es mostra com a "Fiable" o "Per confirmar" segons un llindar de confiança                                           | Must      |
| RF-28 | Reputació     | L'usuari veu l'historial dels seus punts amb el motiu de cadascun                                                               | Should    |
| RF-29 | Reputació     | Rànquing públic dels viatgers més fiables                                                                                       | Could     |
| RF-30 | Mapa          | Mapa interactiu amb les línies de Rodalies i la posició de cada tren en directe                                                 | Must      |
| RF-31 | Mapa          | Cada tren es pinta segons el retard i mostra els minuts (mai només el color)                                                    | Must      |
| RF-32 | Mapa          | El moviment del tren s'interpola entre actualitzacions perquè no salti                                                          | Should    |
| RF-33 | Mapa          | Filtre per línia i per trens amb incidències                                                                                    | Should    |
| RF-34 | Notificacions | Els canvis del tren seguit (retard, report fiable, cancel·lació) arriben a l'app al moment, sense refrescar                     | Must      |
| RF-35 | Notificacions | Abans d'un trajecte habitual, avís amb el retard previst ("pots sortir 7 min més tard") (Proposta)                              | Should    |
| RF-36 | Notificacions | Notificacions push amb l'app tancada                                                                                            | Could     |
| RF-37 | Històric      | El sistema guarda el retard de cada tren per dia i parada                                                                       | Must      |
| RF-38 | Històric      | Estadístiques de puntualitat per tren i dia de la setmana ("arriba tard el 60% dels dilluns")                                   | Must      |
| RF-39 | Històric      | Previsió del retard combinant retard actual, històric i reports (Proposta)                                                      | Should    |
| RF-40 | Històric      | Rànquing setmanal dels trens i línies més impuntuals                                                                            | Could     |
| RF-41 | Administració | L'administrador elimina reports i bloqueja usuaris                                                                              | Should    |
| RF-42 | Administració | Mode de reproducció: tornar a emetre un dia gravat per fer la demo amb incidències reals (Proposta)                             | Should    |

## 5. Requeriments no funcionals

Els 16 requeriments no funcionals fixen xifres concretes perquè es puguin comprovar a la demo.

| ID     | Categoria      | Requeriment                                                                                                                     |
|--------|----------------|---------------------------------------------------------------------------------------------------------------------------------|
| RNF-01 | Temps real     | Un canvi al feed de Renfe arriba a la pantalla de l'usuari en menys de 5 s des que el recol·lector el llegeix                   |
| RNF-02 | Temps real     | Un report d'un usuari arriba als altres viatgers del mateix tren en menys d'1 s                                                 |
| RNF-03 | Rendiment      | Les consultes d'estat en directe (tren, mapa) responen en menys de 50 ms al servidor                                            |
| RNF-04 | Rendiment      | El sistema suporta tots els trens actius de Rodalies a l'hora punta sense retard acumulat a la cua                              |
| RNF-05 | Fiabilitat     | Si un worker cau, en reiniciar-se reprocessa els events pendents sense perdre'n cap (consumer groups + ACK)                     |
| RNF-06 | Fiabilitat     | Si el feed de Renfe no respon, l'app mostra l'última dada coneguda amb la seva antiguitat, sense errors                         |
| RNF-07 | Disponibilitat | El recol·lector funciona de manera contínua des de l'inici del projecte per acumular històric                                   |
| RNF-08 | Escalabilitat  | Afegir un consumidor nou (p. ex. un worker de reputació) no obliga a modificar els existents                                    |
| RNF-09 | Seguretat      | Contrasenyes guardades amb hash (bcrypt o Argon2); API autenticada amb token                                                    |
| RNF-10 | Seguretat      | Validació i límit de mida de totes les entrades d'usuari; comentaris escapats en mostrar-los                                    |
| RNF-11 | Privacitat     | La ubicació GPS només s'envia amb permís explícit, només mentre l'usuari va al tren, i no es guarda de forma persistent         |
| RNF-12 | Privacitat     | Els reports es mostren amb àlies, mai amb dades personals                                                                       |
| RNF-13 | Usabilitat     | Fer un report requereix com a màxim 2 tocs des de la pantalla del tren                                                          |
| RNF-14 | Usabilitat     | Interfície mobile-first, en català, usable amb una mà; el retard sempre amb número, no només amb color                          |
| RNF-15 | Portabilitat   | Tot el sistema s'aixeca amb una sola comanda (docker compose up)                                                                |
| RNF-16 | Legal          | Les dades de Renfe es fan servir segons la llicència del portal de dades obertes i se'n cita la font a l'app i a la presentació |

## 6. Requeriments de dades i SGBD

La regla de repartiment és simple: si una dada caduca en hores o s'ha de servir en mil·lisegons, va a Redis; si ha d'existir d'aquí a un mes, va a PostgreSQL.

| ID    | Requeriment                                                                                 | SGBD                                                                                             |
|-------|---------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------|
| RD-01 | Tots els events (feed de Renfe i reports) entren per una cua d'events ordenada i persistent | Redis Streams                                                                                    |
| RD-02 | Diversos consumidors independents llegeixen la cua i confirmen el que processen             | Redis consumer groups                                                                            |
| RD-03 | L'estat actual de cada tren es consulta per clau i caduca sol                               | Redis Hash + TTL                                                                                 |
| RD-04 | Les posicions dels trens permeten cerques per distància (trens a prop, verificació GPS)     | Redis GEO                                                                                        |
| RD-05 | Els canvis s'envien als clients subscrits a un tren o al mapa                               | Redis Pub/Sub                                                                                    |
| RD-06 | Els reports recents d'un tren s'ordenen per temps i caduquen                                | Redis Sorted Set + TTL                                                                           |
| RD-07 | La reputació actual i el rànquing es consulten a l'instant                                  | Redis Sorted Set                                                                                 |
| RD-08 | Límit de reports per usuari en una finestra de temps                                        | Redis INCR + EXPIRE                                                                              |
| RD-09 | Horaris oficials (estacions, línies, viatges, parades, recorreguts)                         | PostgreSQL                                                                                       |
| RD-10 | Usuaris, trajectes guardats, check-ins, reports i vots, amb integritat referencial          | PostgreSQL                                                                                       |
| RD-11 | Historial auditable de reputació (cada punt amb el seu motiu)                               | PostgreSQL                                                                                       |
| RD-12 | Històric de retards per tren, dia i parada, consultable amb agregacions                     | PostgreSQL, o Redis Time Series si l'equip vol que l'analítica també llueixi Redis (a comprovar) |
| RD-13 | La cua es manté acotada en mida (MAXLEN) per no esgotar memòria                             | Redis                                                                                            |
| RD-14 | Redis amb persistència AOF activada per no perdre l'estat en reiniciar                      | Redis                                                                                            |

**Claus de Redis previstes:** stream:feed, stream:reports, train:{trip_id}, trains:geo, trains:seen, trip:{trip_id}:reports, trip:{trip_id}:riders, incident:{id}, rep:ranking, ratelimit:{user}, canals trip:{trip_id} i trains:all.

**Taules de PostgreSQL:** stations, routes, trips, stop_times, shapes, calendar, calendar_dates, stop_delays, users, tickets, checkins, reports, report_votes, reputation_events. L'esquema ja és a db/init.sql.

## 7. Arquitectura i requeriments tècnics

L'arquitectura és orientada a events: les dues fonts escriuen a una sola cua de Redis i quatre workers independents la consumeixen.

![Arquitectura orientada a events: 2 fonts, 1 cua, 4 workers, 2 SGBD](img/arquitectura.png)

arquitectura orientada a events · 2 fonts, 1 cua, 4 workers, 2 SGBD

Cada worker és un consumer group propi, així que se'n pot afegir un de nou sense tocar els altres (RNF-08).

| ID    | Requeriment tècnic                                                                                                     |
|-------|------------------------------------------------------------------------------------------------------------------------|
| RT-01 | Recol·lector i workers en Python (ja implementats al paquet rodalies-live)                                             |
| RT-02 | API en ASP.NET Core + SignalR o FastAPI + WebSockets (pendent de decidir per l'equip)                                  |
| RT-03 | Frontend PWA mobile-first amb Leaflet i OpenStreetMap per al mapa                                                      |
| RT-04 | Redis 7.4 o superior amb AOF; RedisInsight per ensenyar claus i streams a la demo                                      |
| RT-05 | PostgreSQL 16 amb l'extensió pg_trgm per a la cerca aproximada d'estacions                                             |
| RT-06 | Docker Compose per a tots els serveis; codi a GitHub amb README d'instal·lació                                         |
| RT-07 | Integració amb Renfe: horari GTFS estàtic + feeds GTFS-RT trip_updates, vehicle_positions i alerts, llegits cada 30 s  |
| RT-08 | Desplegament de la demo en un servidor accessible amb HTTPS (el navegador només dona GPS i instal·lació PWA amb HTTPS) |
| RT-09 | OCR de bitllets, si es fa: Tesseract al servidor o ML Kit al mòbil                                                     |

## 8. Fora d'abast, riscos i supòsits

**Fora de la versió 1 (Won't):**

- Autobusos (urbans i interurbans) i altres operadors (FGC, Renfe Mitjana Distància)

- Compra o validació de bitllets: la cartera només guarda trajectes, no és un títol de transport

- Apps natives d'iOS i Android (només PWA)

- Planificador de rutes amb transbordaments

**Riscos:**

| Risc                                                            | Impacte                          | Mitigació                                                                                |
|-----------------------------------------------------------------|----------------------------------|------------------------------------------------------------------------------------------|
| Un altre grup tria Redis i perdem el sorteig                    | Cal canviar d'SGBD               | Pla B preparat: mateixa idea amb MongoDB + InfluxDB                                      |
| El feed de Renfe deixa de funcionar o canvia de format          | Sense dades en directe a la demo | Gravar dies reals al stream i reproduir-los (RF-42)                                      |
| L'horari oficial té mancances a Catalunya (p. ex. RG1 com a R1) | Trens que no es poden emparellar | Comprovar les línies carregades i triar per a la demo una que surti bé                   |
| El dia de la demo els trens van puntuals                        | Demo freda                       | Reproduir un matí amb incidències gravat prèviament                                      |
| Pocs usuaris reals                                              | Reports buits                    | La classe participa a la demo amb el mòbil; dades de prova per a l'històric de reputació |
| L'OCR no reconeix bé els bitllets                               | Funcionalitat trencada           | OCR és Could; el flux manual és el principal                                             |
| Massa abast per a 4 persones                                    | Moltes coses a mitges            | Fer primer tots els Must, i els Should només si sobra temps                              |

**Supòsits:**

- Els feeds GTFS i GTFS-RT de Renfe continuen sent oberts i gratuïts durant el projecte

- El trip_id del feed en temps real coincideix amb el de l'horari estàtic

- L'equip disposa d'un servidor o PC sempre encès per al recol·lector

- Pendent de confirmar amb el professor: que Redis com a SGBD principal + PostgreSQL de suport és acceptable

## 9. Pla de treball i criteris d'acceptació

El projecte es construeix en 4 fases d'una setmana; cada fase acaba amb alguna cosa que funciona i es pot ensenyar.

| Fase | Objectiu                                                                                  | Requeriments                                                      |
|------|-------------------------------------------------------------------------------------------|-------------------------------------------------------------------|
| 1    | Dades entrant: Docker Compose, horari carregat, recol·lector i workers acumulant històric | RD-01 a RD-05, RD-09, RF-37, RNF-05, RNF-07, RNF-15               |
| 2    | Seguir un tren: comptes, selecció de trajecte, cartera, retard i parades en directe       | RF-01, RF-02, RF-04 a RF-06, RF-10 a RF-13, RF-15, RF-34          |
| 3    | Viatgers: check-in, reports, confirmacions, caducitat, antispam i mapa                    | RF-16, RF-18, RF-20 a RF-22, RF-30, RF-31                         |
| 4    | Confiança i anàlisi: reputació, estadístiques de puntualitat i assaig de la demo          | RF-23 a RF-25, RF-27, RF-38; els Should segons el temps que quedi |

**Repartiment proposat:** persona 1, recol·lector i Redis Streams; persona 2, històric, estadístiques i reputació; persona 3, API, reports i temps real; persona 4, PWA i mapa. Tothom prepara una part de la presentació teòrica de Redis.

**Criteris d'acceptació de la demo en viu:**

- ☐ Un usuari afegeix el seu trajecte i veu el retard real del tren en menys de 30 segons

- ☐ Un company fa un report des del mòbil i apareix a la pantalla del projector en menys d'1 segon

- ☐ Tres companys confirmen el report i passa de "Per confirmar" a "Fiable"

- ☐ El mapa mostra els trens de Rodalies movent-se amb dades reals de Renfe

- ☐ Es mostra una estadística de puntualitat calculada amb setmanes d'històric propi

- ☐ S'atura un worker, s'envien events, es torna a engegar i no se'n perd cap (es veu a RedisInsight)

- ☐ Tot el sistema s'aixeca amb docker compose up davant la classe
