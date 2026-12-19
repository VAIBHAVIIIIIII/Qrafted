#!/usr/bin/env bash
# Install or update Qrafted on one Ubuntu server (22.04 or 24.04), behind Caddy with HTTPS.
#
#   sudo bash deploy/install.sh example.com you@example.com
#
# Run it from a copy of the code (for example a git clone). It is safe to run again to update: the code in
# /opt/qrafted is replaced, while /etc/qrafted/env and the data in /var/lib/qrafted are kept.
#
#   /opt/qrafted             the code (owned by root, read-only for the service)
#   /var/lib/qrafted/data    control.db, library.db, syllabus.db, institutes/<code>/...
#   /var/lib/qrafted/backups nightly archives (also copied off the machine, see docs/DEPLOY.md)
#   /etc/qrafted/env         settings and secrets (640, root:qrafted)
set -euo pipefail

DOMAIN="${1:-}"
EMAIL="${2:-}"
if [[ -z "$DOMAIN" || -z "$EMAIL" ]]; then
  echo "Usage: sudo bash deploy/install.sh <domain> <e-mail for Let's Encrypt>" >&2
  exit 2
fi
if [[ ! "$DOMAIN" =~ ^[a-z0-9.-]+\.[a-z]{2,}$ ]]; then
  echo "The domain must look like example.com (lowercase)." >&2
  exit 2
fi
if [[ ! "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]]; then
  echo "The e-mail address does not look right: $EMAIL" >&2
  exit 2
fi
if [[ "$(id -u)" != 0 ]]; then
  echo "Run as root: sudo bash deploy/install.sh $DOMAIN $EMAIL" >&2
  exit 1
fi
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ ! -f "$SRC/server.py" ]]; then
  echo "Run this from the Qrafted code (server.py not found in $SRC)." >&2
  exit 1
fi

echo "== Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
# python3-cryptography: web push; python3-pil: compressing pictures; sqlite3: inspecting files by hand
apt-get install -y -q python3 python3-cryptography python3-pil sqlite3 poppler-utils rsync curl gnupg debian-keyring debian-archive-keyring apt-transport-https
# pypdf: splitting PDFs into page groups for Gemini (Ubuntu 24.04 packages it; 22.04 gets this exact, tested version from PyPI)
apt-get install -y -q python3-pypdf 2>/dev/null || { apt-get install -y -q python3-pip && pip3 install -q pypdf==6.17.0 2>/dev/null || pip3 install -q --break-system-packages pypdf==6.17.0; }
# LibreOffice without a desktop: Word files to PDF for Gemini, and MathType / ChemDraw drawings (EMF, WMF) to pictures
apt-get install -y -q --no-install-recommends libreoffice-writer-nogui libreoffice-draw-nogui 2>/dev/null \
  || apt-get install -y -q --no-install-recommends libreoffice-writer libreoffice-draw
if ! command -v caddy >/dev/null; then
  # Caddy's official package repository (https://caddyserver.com/docs/install#debian-ubuntu-raspbian)
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi

echo "== User and folders"
id qrafted >/dev/null 2>&1 || useradd --system --home-dir /var/lib/qrafted --shell /usr/sbin/nologin qrafted
install -d -o qrafted -g qrafted -m 700 /var/lib/qrafted /var/lib/qrafted/data /var/lib/qrafted/backups
install -d -o root -g qrafted -m 750 /etc/qrafted

echo "== Code -> /opt/qrafted"
install -d -o root -g root -m 755 /opt/qrafted
rsync -a --delete --exclude '.git' --exclude 'data/' --exclude 'backups/' --exclude '__pycache__' \
  --exclude '.env' --exclude '*.db' "$SRC/" /opt/qrafted/
chown -R root:root /opt/qrafted
chmod -R go-w /opt/qrafted

echo "== Settings (/etc/qrafted/env)"
if [[ ! -f /etc/qrafted/env ]]; then
  umask 077
  sed -e "s/^QRAFTED_DOMAIN=.*/QRAFTED_DOMAIN=$DOMAIN/" \
      -e "s#^QRAFTED_BASE_URL=.*#QRAFTED_BASE_URL=https://$DOMAIN#" \
      -e "s/^VAPID_SUBJECT=.*/VAPID_SUBJECT=mailto:$EMAIL/" \
      -e "/^VAPID_PUBLIC_KEY=/d" -e "/^VAPID_PRIVATE_KEY=/d" \
      /opt/qrafted/deploy/env.example > /etc/qrafted/env
  # new web push keys for this server
  python3 /opt/qrafted/tools/vapid_keys.py | grep -E '^VAPID_(PUBLIC|PRIVATE)_KEY=' >> /etc/qrafted/env || \
    echo "Note: python3-cryptography is missing, so web push stays off." >&2
  chown root:qrafted /etc/qrafted/env
  chmod 640 /etc/qrafted/env
  echo "Wrote /etc/qrafted/env. Add GEMINI_API_KEY, SMTP_* and QRAFTED_BACKUP_COPY there."
else
  echo "Kept the existing /etc/qrafted/env."
fi

echo "== First start: data files and the owner account"
OWNER_PASSWORD=""
if [[ ! -f "$(sed -n 's/^QRAFTED_DATA=//p' /etc/qrafted/env | tail -n 1)/control.db" ]]; then
  OWNER_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(15))')"
fi
# prepare_data creates control.db and the owner (with this password, only on the very first run), builds the
# syllabus table, and brings every institute's file up to date
# (the env file is not sourced: systemd reads values with spaces that a shell would run as commands)
DATA_DIR="$(sed -n 's/^QRAFTED_DATA=//p' /etc/qrafted/env | tail -n 1)"
DATA_DIR="${DATA_DIR:-/var/lib/qrafted/data}"
(cd /opt/qrafted && runuser -u qrafted -- env QRAFTED_OWNER_PASSWORD="$OWNER_PASSWORD" QRAFTED_DATA="$DATA_DIR" \
  python3 -s -c 'import server; server.prepare_data()' >/dev/null)

echo "== Services"
install -m 644 /opt/qrafted/deploy/qrafted.service /etc/systemd/system/qrafted.service
install -m 644 /opt/qrafted/deploy/qrafted-backup.service /etc/systemd/system/qrafted-backup.service
install -m 644 /opt/qrafted/deploy/qrafted-backup.timer /etc/systemd/system/qrafted-backup.timer
systemctl daemon-reload
systemctl enable --now qrafted.service qrafted-backup.timer
systemctl restart qrafted.service

echo "== Caddy"
if [[ -f /etc/caddy/Caddyfile ]] && ! grep -q 'Qrafted behind Caddy' /etc/caddy/Caddyfile; then
  cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.before-qrafted.$(date +%Y%m%d%H%M%S)"
fi
sed "s/__ACME_EMAIL__/$EMAIL/" /opt/qrafted/deploy/Caddyfile > /etc/caddy/Caddyfile
install -d -o caddy -g caddy /var/log/caddy
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
# validating as root creates the log file as root's: give the folder back to Caddy, which runs as its own user
chown -R caddy:caddy /var/log/caddy
systemctl enable caddy
systemctl reload caddy || systemctl restart caddy

if command -v ufw >/dev/null && ufw status | grep -q 'Status: active'; then
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
fi

echo "== Check"
for i in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -fsS http://127.0.0.1:8000/api/health && echo

echo
echo "Qrafted is installed."
echo "  Owner panel: https://$DOMAIN/owner   (username: owner)"
if [[ -n "$OWNER_PASSWORD" ]]; then
  echo "  Owner password: $OWNER_PASSWORD"
  echo "  Write it down now; it is not stored anywhere in plain text. Change it after signing in."
fi
echo "  DNS: an A record for $DOMAIN and for *.$DOMAIN pointing at this server."
echo "  Next: set QRAFTED_BACKUP_COPY (docs/DEPLOY.md), then: sudo systemctl start qrafted-backup"
