#!/usr/bin/env bash
# Com està el servidor? Contenidors, recol·lector de Renfe, cues de Redis, memòria i disc.
#
#     deploy/estat.sh
set -uo pipefail
cd "$(dirname "$0")/.."

COMPOSE="docker compose -f docker-compose.prod.yml --env-file .env.prod"
REDIS="$COMPOSE exec -T redis redis-cli"

echo "== Contenidors"
$COMPOSE ps --format "table {{.Service}}\t{{.Status}}"

echo
echo "== Recol·lector de Renfe (última volta, ha de ser de fa menys d'1 min)"
$REDIS GET ingest:heartbeat
$COMPOSE logs --tail 1 ingest 2>/dev/null | tail -1

echo
echo "== Redis"
echo "Trens al mapa: $($REDIS ZCARD trains:geo)"
echo "Entrades a stream:feed: $($REDIS XLEN stream:feed)"
$REDIS INFO memory | grep -E '^used_memory_human|^maxmemory_human'
echo "Equips de stream:feed (pending = per confirmar, lag = per llegir; han de ser 0 o gairebé):"
$REDIS XINFO GROUPS stream:feed | paste - - | grep -E '^(name|pending|lag)' | paste - - -

echo
echo "== Servidor"
free -h | head -2
df -h / | tail -1
