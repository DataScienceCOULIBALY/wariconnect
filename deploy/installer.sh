#!/usr/bin/env bash
# Installation de Wariconnect sur un VPS Ubuntu 22.04 / 24.04 (à lancer en root).
# Usage : sudo bash deploy/installer.sh ton-domaine.com
#     ou : sudo bash deploy/installer.sh           (sans domaine : test avec l'IP du serveur, sans HTTPS)
# Le script ne touche pas aux autres sites du serveur (pare-feu et site Nginx par défaut inchangés).
set -euo pipefail

DOMAINE="${1:-}"
PORT="${PORT:-8000}"
if ss -ltn | grep -q ":$PORT "; then
  echo "Le port $PORT est déjà utilisé sur ce serveur. Relance avec : PORT=8010 sudo -E bash $0 $DOMAINE"
  exit 1
fi
if [ -z "$DOMAINE" ]; then
  DOMAINE=$(curl -4 -s https://api.ipify.org || hostname -I | awk '{print $1}')
  SANS_DOMAINE=1
  echo ">>> Pas de domaine : installation sur l'IP $DOMAINE (HTTP seulement)."
fi
APP=/srv/wariconnect
REPO=https://github.com/DataScienceCOULIBALY/wariconnect.git

apt-get update
apt-get install -y python3 python3-venv python3-pip git nginx postgresql certbot python3-certbot-nginx curl

# Utilisateur système dédié
id wariconnect >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin wariconnect

# Code
if [ ! -d "$APP/.git" ]; then
  git clone "$REPO" "$APP"
else
  git -C "$APP" pull
fi

# Environnement Python
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --upgrade pip
"$APP/.venv/bin/pip" install -r "$APP/requirements.txt"

# Base de données (mot de passe aléatoire, écrit dans .env s'il est neuf)
DB_PASS=$(openssl rand -hex 16)
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='wariconnect'" | grep -q 1; then
  sudo -u postgres psql -c "CREATE USER wariconnect WITH PASSWORD '$DB_PASS';"
  sudo -u postgres psql -c "CREATE DATABASE wariconnect OWNER wariconnect;"
  NEW_DB=1
fi

if [ ! -f "$APP/.env" ]; then
  cp "$APP/.env.example" "$APP/.env"
  if [ "${SANS_DOMAINE:-0}" = 1 ]; then SCHEMA=http; else SCHEMA=https; fi
  sed -i "s|^SITE_URL=.*|SITE_URL=$SCHEMA://$DOMAINE|" "$APP/.env"
  if [ "${NEW_DB:-0}" = 1 ]; then
    sed -i "s|^DATABASE_URL=.*|DATABASE_URL=postgresql://wariconnect:$DB_PASS@localhost/wariconnect|" "$APP/.env"
  fi
  "$APP/.venv/bin/python" "$APP/deploy/generer_cles.py" | while IFS='=' read -r k v; do
    sed -i "s|^$k=.*|$k=$v|" "$APP/.env"
  done
  echo ">>> Ouvre $APP/.env et mets au moins ADMIN_PASSWORD et CLOUDINARY_URL."
fi
chmod 600 "$APP/.env"
chown -R wariconnect:www-data "$APP"
chmod 750 "$APP"

# Service + Nginx
sed "s/127.0.0.1:8000/127.0.0.1:$PORT/" "$APP/deploy/wariconnect.service" > /etc/systemd/system/wariconnect.service
if [ "${SANS_DOMAINE:-0}" = 1 ]; then
  sed -e "s/server_name ton-domaine.com www.ton-domaine.com;/server_name $DOMAINE;/" \
      -e "s/127.0.0.1:8000/127.0.0.1:$PORT/" \
      "$APP/deploy/nginx-wariconnect.conf" > /etc/nginx/sites-available/wariconnect
else
  sed -e "s/ton-domaine.com/$DOMAINE/g" -e "s/127.0.0.1:8000/127.0.0.1:$PORT/" \
      "$APP/deploy/nginx-wariconnect.conf" > /etc/nginx/sites-available/wariconnect
fi
ln -sf /etc/nginx/sites-available/wariconnect /etc/nginx/sites-enabled/wariconnect
nginx -t
systemctl daemon-reload
systemctl enable --now wariconnect
systemctl reload nginx

# Pare-feu : si ufw est actif, on ouvre seulement HTTP/HTTPS (rien d'autre n'est modifié)
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 'Nginx Full'
fi

if [ "${SANS_DOMAINE:-0}" = 1 ]; then
  echo ">>> Site de test : http://$DOMAINE  (si le site par défaut du serveur s'affiche, vois deploy/README.md)"
  echo ">>> Quand tu auras un domaine : sudo bash $APP/deploy/installer.sh ton-domaine.com puis certbot."
else
  echo ">>> Quand le DNS de $DOMAINE pointe vers ce serveur, lance :"
  echo "    certbot --nginx -d $DOMAINE -d www.$DOMAINE"
fi
