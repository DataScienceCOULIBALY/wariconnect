#!/usr/bin/env bash
# Installation de Wariconnect sur un VPS Ubuntu 22.04 / 24.04 (à lancer en root).
# Usage : sudo bash deploy/installer.sh ton-domaine.com
set -euo pipefail

DOMAINE="${1:?Donne ton domaine : sudo bash deploy/installer.sh ton-domaine.com}"
APP=/srv/wariconnect
REPO=https://github.com/DataScienceCOULIBALY/wariconnect.git

apt-get update
apt-get install -y python3 python3-venv python3-pip git nginx postgresql certbot python3-certbot-nginx ufw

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
  sed -i "s|^SITE_URL=.*|SITE_URL=https://$DOMAINE|" "$APP/.env"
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
cp "$APP/deploy/wariconnect.service" /etc/systemd/system/wariconnect.service
sed "s/ton-domaine.com/$DOMAINE/g" "$APP/deploy/nginx-wariconnect.conf" > /etc/nginx/sites-available/wariconnect
ln -sf /etc/nginx/sites-available/wariconnect /etc/nginx/sites-enabled/wariconnect
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl daemon-reload
systemctl enable --now wariconnect
systemctl reload nginx

# Pare-feu
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable

echo ">>> Quand le DNS de $DOMAINE pointe vers ce serveur, lance :"
echo "    certbot --nginx -d $DOMAINE -d www.$DOMAINE"
