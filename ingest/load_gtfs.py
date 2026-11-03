"""Carrega l'horari oficial de Renfe (GTFS estàtic) a PostgreSQL (RD-09 · bloc 2).

Pendent d'implementar. Ha d'omplir, en aquest ordre per les claus foranes:
stations, routes, calendar, calendar_dates, trips, stop_times i shapes
(vegeu db/postgres/init.sql).

S'executarà amb:  docker compose run --rm ingest python load_gtfs.py
"""

if __name__ == "__main__":
    raise SystemExit("load_gtfs.py encara no està implementat")
