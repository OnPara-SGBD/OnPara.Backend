#!/usr/bin/env bash
# Crea .env.prod amb contrasenyes noves i aleatòries. S'executa UNA sola vegada, al servidor:
#
#     deploy/crea-secrets.sh onpara-demo.spaincentral.cloudapp.azure.com
#
# .env.prod no es puja mai a GitHub (és a .gitignore) i només el pot llegir el teu usuari.
# Si ja existeix, no el toca: canviar les contrasenyes amb les bases plenes les deixaria inaccessibles.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ $# -ne 1 ]; then
  echo "Ús: $0 <domini>   (p. ex. onpara-demo.spaincentral.cloudapp.azure.com)" >&2
  exit 1
fi
if [ -e .env.prod ]; then
  echo ".env.prod ja existeix: no el toco. Si de debò el vols refer, esborra'l abans (i les bases: docker compose ... down -v)." >&2
  exit 1
fi

# Hexadecimal: segur dins d'una URL (redis://:contrasenya@redis...) sense haver-lo d'escapar
secret() { openssl rand -hex "$1"; }

umask 077   # el fitxer neix amb permisos 600: només el pot llegir el teu usuari
cat > .env.prod <<EOF
# OnPara · secrets de producció. NO el pugis a GitHub ni l'enviïs per xat.
DOMAIN=$1
POSTGRES_PASSWORD=$(secret 24)
REDIS_PASSWORD=$(secret 24)
JWT_SECRET=$(secret 32)
# Contrasenya dels usuaris de les dades de prova (demo, jordi, marta, pau i admin)
SEED_PASSWORD=$(secret 6)
EOF

echo "Fet: .env.prod amb contrasenyes noves per a $1"
echo "La contrasenya dels usuaris de prova (també 'admin') és:"
grep '^SEED_PASSWORD=' .env.prod | cut -d= -f2
echo "Apunta-la en un lloc segur i comparteix-la només amb el grup."
