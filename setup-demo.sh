#!/usr/bin/env bash
set -Eeuo pipefail
umask 027

# One-time setup for the MSA Helpdesk demo on Ubuntu 24.04.
# Does not install/configure PostgreSQL, Nginx, Caddy, systemd units, or firewall rules.

if [[ ${EUID} -ne 0 ]]; then
  echo "Run: sudo bash setup-demo.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || {
  echo "This demo setup is intended for Ubuntu 24.04 (found $PRETTY_NAME)." >&2
  exit 1
}

APP_USER="${SUDO_USER:-deploy}"
id "$APP_USER" >/dev/null 2>&1 || { echo "Linux user '$APP_USER' does not exist." >&2; exit 1; }
APP_HOME=/opt/msa-helpdesk-demo
DATA_HOME=/var/lib/msa-helpdesk-demo
LOG_HOME=/var/log/msa-helpdesk-demo
ENV_FILE=/etc/msa-helpdesk-demo.env
PORT=18765

if ss -ltnH "sport = :$PORT" | grep -q .; then
  echo "Port $PORT is already in use. Nothing was stopped or changed." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates openssl gnupg util-linux iproute2 >/dev/null

# Install cloudflared from Cloudflare's signed Ubuntu/Debian package repository.
if ! command -v cloudflared >/dev/null 2>&1; then
  install -d -m 0755 /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  chmod 0644 /usr/share/keyrings/cloudflare-main.gpg
  printf '%s\n' 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
    > /etc/apt/sources.list.d/cloudflared.list
  apt-get update -qq
  apt-get install -y -qq cloudflared >/dev/null
fi
cloudflared --version

install -d -o "$APP_USER" -g "$APP_USER" -m 0750 "$APP_HOME" "$DATA_HOME" "$LOG_HOME"
# Replace only this demo's application source; persistent data and logs are separate.
rm -rf "$APP_HOME/app" "$APP_HOME/alembic" "$APP_HOME/static"
cp -a "$SCRIPT_DIR/app" "$SCRIPT_DIR/alembic" "$SCRIPT_DIR/static" "$APP_HOME/"
cp "$SCRIPT_DIR/alembic.ini" "$SCRIPT_DIR/requirements.txt" "$APP_HOME/"
for f in helpdesk-on.sh helpdesk-off.sh helpdesk-admin.sh; do
  install -m 0750 -o "$APP_USER" -g "$APP_USER" "$SCRIPT_DIR/$f" "$APP_HOME/$f"
done

if [[ ! -x "$APP_HOME/venv/bin/python" ]]; then
  runuser -u "$APP_USER" -- python3 -m venv "$APP_HOME/venv"
fi
runuser -u "$APP_USER" -- "$APP_HOME/venv/bin/pip" install --disable-pip-version-check -r "$APP_HOME/requirements.txt"

if [[ ! -f "$ENV_FILE" ]]; then
  JWT_SECRET_KEY="$(openssl rand -hex 32)"
  cat > "$ENV_FILE" <<ENV
APP_USER=$APP_USER
DATABASE_URL=sqlite:////var/lib/msa-helpdesk-demo/helpdesk.db
JWT_SECRET_KEY=$JWT_SECRET_KEY
COOKIE_SECURE=true
TRACE_ENABLED=true
TRACE_BUFFER_SIZE=2000
ENV
fi
chown root:"$APP_USER" "$ENV_FILE"
chmod 0640 "$ENV_FILE"

chown -R "$APP_USER:$APP_USER" "$APP_HOME" "$DATA_HOME" "$LOG_HOME"
runuser -u "$APP_USER" -- bash -c \
  'set -e; set -a; . /etc/msa-helpdesk-demo.env; set +a; cd /opt/msa-helpdesk-demo; ./venv/bin/alembic upgrade head; ./venv/bin/python -m app.cli seed'

install -d -o "$APP_USER" -g "$APP_USER" -m 0750 "$APP_HOME/run"
echo
echo "Setup complete. App files: $APP_HOME"
echo "Persistent SQLite database: $DATA_HOME/helpdesk.db"
echo "Logs: $LOG_HOME"
echo "Next, as $APP_USER run: cd $APP_HOME && ./helpdesk-admin.sh && ./helpdesk-on.sh"
echo "To stop both processes: cd $APP_HOME && ./helpdesk-off.sh"
