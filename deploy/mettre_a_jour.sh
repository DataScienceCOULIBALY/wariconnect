#!/usr/bin/env bash
# Mise à jour après un nouveau commit : sudo bash /srv/wariconnect/deploy/mettre_a_jour.sh
set -euo pipefail
APP=/srv/wariconnect
sudo -u wariconnect git -C "$APP" pull
sudo -u wariconnect "$APP/.venv/bin/pip" install -r "$APP/requirements.txt"
systemctl restart wariconnect
systemctl status wariconnect --no-pager | head -5
