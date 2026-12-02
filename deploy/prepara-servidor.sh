#!/usr/bin/env bash
# Prepara un servidor Ubuntu 24.04 nou per a OnPara. S'executa UNA vegada, amb sudo, des del repositori:
#
#     sudo deploy/prepara-servidor.sh
#
# Què fa (i per què):
#  1. Actualitza el sistema i instal·la Docker, git, el tallafocs (ufw) i fail2ban.
#  2. Tallafocs: només entren SSH (22), HTTP (80) i HTTPS (443). Tota la resta, tancada.
#  3. SSH només amb clau: sense contrasenyes ni root (si ja tens la clau posada, com a Azure).
#  4. fail2ban: bloqueja les adreces que proven contrasenyes per SSH.
#  5. Actualitzacions de seguretat automàtiques cada dia, sense reiniciar sol el servidor.
#  6. 2 GB de memòria d'intercanvi (swap), perquè res no caigui per un pic de memòria.
#  7. Còpia de seguretat de les bases cada nit a les 4:30 (deploy/copia-seguretat.sh).
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Executa'l amb sudo: sudo $0" >&2
  exit 1
fi
USER_NAME=${SUDO_USER:?Executa-ho amb sudo des del teu usuari, no com a root}
REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
export DEBIAN_FRONTEND=noninteractive

echo "== 1. Sistema i paquets"
apt-get update -q
apt-get -y -q full-upgrade
apt-get -y -q install docker.io docker-compose-v2 git ufw fail2ban unattended-upgrades openssl cron
systemctl enable --now docker
usermod -aG docker "$USER_NAME"

echo "== 2. Tallafocs: només 22, 80 i 443"
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable

echo "== 3. SSH només amb clau"
KEYS="/home/$USER_NAME/.ssh/authorized_keys"
if [ -s "$KEYS" ]; then
  cat > /etc/ssh/sshd_config.d/90-onpara.conf <<'EOF'
# OnPara: només s'entra amb clau SSH, mai amb contrasenya ni com a root
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
  sshd -t                 # si la configuració tingués un error, s'aturaria aquí sense tancar-te fora
  systemctl reload ssh
else
  echo "   AVÍS: $KEYS és buit. No desactivo les contrasenyes per no deixar-te fora." >&2
fi

echo "== 4. fail2ban per a SSH"
systemctl enable --now fail2ban

echo "== 5. Actualitzacions de seguretat automàtiques"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
# Que no reiniciï sol el servidor (podria ser enmig de la demo)
echo 'Unattended-Upgrade::Automatic-Reboot "false";' > /etc/apt/apt.conf.d/52onpara-no-reboot

echo "== 6. Swap de 2 GB"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== 7. Còpia de seguretat cada nit a les 4:30"
CRON_LINE="30 4 * * * cd $REPO_DIR && deploy/copia-seguretat.sh >> $REPO_DIR/backups/cron.log 2>&1"
mkdir -p "$REPO_DIR/backups"
chown "$USER_NAME": "$REPO_DIR/backups"
( crontab -u "$USER_NAME" -l 2>/dev/null | grep -v copia-seguretat.sh; echo "$CRON_LINE" ) | crontab -u "$USER_NAME" -

echo
echo "Fet. Surt i torna a entrar per SSH (perquè el teu usuari pugui fer servir Docker) i segueix amb el pas següent de deploy/README.md."
