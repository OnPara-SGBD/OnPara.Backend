#!/usr/bin/env bash
# Còpia de seguretat de PostgreSQL i Redis. El servidor la fa sola cada nit (vegeu README.md, cron).
# Es guarden les dels últims 7 dies a backups/ (fora de GitHub).
#
#     deploy/copia-seguretat.sh
set -euo pipefail
cd "$(dirname "$0")/.."

COMPOSE="docker compose -f docker-compose.prod.yml --env-file .env.prod"
DAY=$(date +%Y-%m-%d)
mkdir -p backups
chmod 700 backups

# PostgreSQL: usuaris, reports, reputació, horari...
$COMPOSE exec -T postgres pg_dump -U onpara onpara | gzip > "backups/postgres-$DAY.sql.gz"

# Redis: es demana una foto (BGSAVE) i es copia el fitxer. L'AOF ja el protegeix d'un reinici;
# això és per si es perdés el disc o algú esborrés el volum.
$COMPOSE exec -T redis redis-cli BGSAVE > /dev/null
sleep 5
$COMPOSE cp redis:/data/dump.rdb "backups/redis-$DAY.rdb"

# Només les dels últims 7 dies
find backups -type f -mtime +7 -delete

echo "Còpia feta a backups/ ($DAY):"
ls -lh backups | tail -n +2
