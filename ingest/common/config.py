"""Configuració comuna de la ingesta, llegida de variables d'entorn."""

import os

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://onpara:onpara@localhost:5432/onpara")

# Cada quant es llegeix el feed de Renfe (RT-07)
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))

# Feeds GTFS-RT de Renfe (Cercanías de tot Espanya, sense clau). Format binari (protobuf):
# ocupa 5 vegades menys que la versió .json i porta bé els accents.
RENFE_TRIP_UPDATES_URL = os.getenv("RENFE_TRIP_UPDATES_URL", "https://gtfsrt.renfe.com/trip_updates.pb")
RENFE_VEHICLE_POSITIONS_URL = os.getenv("RENFE_VEHICLE_POSITIONS_URL", "https://gtfsrt.renfe.com/vehicle_positions.pb")
RENFE_ALERTS_URL = os.getenv("RENFE_ALERTS_URL", "https://gtfsrt.renfe.com/alerts.pb")
# Els trens de Rodalies de Catalunya: trip_id "5136J25601R1" (el mateix que l'horari estàtic).
# "51" és Rodalies de Catalunya; els 3 caràcters següents ("35X", "36J"...) són la versió de
# l'horari i canvien quan Renfe en publica un de nou, per això només es mira el "51".
RODALIES_TRIP_PREFIX = os.getenv("RODALIES_TRIP_PREFIX", "51")

# Horari oficial de Renfe (GTFS estàtic de Cercanías, tot Espanya). El renoven cada dia.
GTFS_URL = os.getenv("GTFS_URL", "https://ssl.renfe.com/ftransit/Fichero_CER_FOMENTO/fomento_transit.zip")
# Les línies de Rodalies de Catalunya són les del nucli 51 (route_id "51T0093R11"...)
GTFS_ROUTE_PREFIX = os.getenv("GTFS_ROUTE_PREFIX", "51")

# Mida màxima aproximada dels streams perquè no esgotin la memòria (RD-13)
STREAM_MAXLEN = int(os.getenv("STREAM_MAXLEN", "100000"))
