"""Configuració comuna de la ingesta, llegida de variables d'entorn."""

import os

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://onpara:onpara@localhost:5432/onpara")

# Cada quant es llegeix el feed de Renfe (RT-07)
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))

# URL dels feeds GTFS-RT de Renfe (trip_updates, vehicle_positions, alerts).
# Pendent: posar-hi les del portal de dades obertes de Renfe.
RENFE_TRIP_UPDATES_URL = os.getenv("RENFE_TRIP_UPDATES_URL", "")
RENFE_VEHICLE_POSITIONS_URL = os.getenv("RENFE_VEHICLE_POSITIONS_URL", "")
RENFE_ALERTS_URL = os.getenv("RENFE_ALERTS_URL", "")

# Horari oficial de Renfe (GTFS estàtic de Cercanías, tot Espanya). El renoven cada dia.
GTFS_URL = os.getenv("GTFS_URL", "https://ssl.renfe.com/ftransit/Fichero_CER_FOMENTO/fomento_transit.zip")
# Les línies de Rodalies de Catalunya són les del nucli 51 (route_id "51T0093R11"...)
GTFS_ROUTE_PREFIX = os.getenv("GTFS_ROUTE_PREFIX", "51")

# Mida màxima aproximada dels streams perquè no esgotin la memòria (RD-13)
STREAM_MAXLEN = int(os.getenv("STREAM_MAXLEN", "100000"))
