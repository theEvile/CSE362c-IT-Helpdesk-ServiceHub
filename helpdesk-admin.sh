#!/usr/bin/env bash
set -Eeuo pipefail
APP_HOME=/opt/msa-helpdesk-demo
ENV_FILE=/etc/msa-helpdesk-demo.env
[[ -r "$ENV_FILE" ]] || { echo "Run setup-demo.sh first." >&2; exit 1; }
set -a; . "$ENV_FILE"; set +a
[[ "$(id -un)" == "$APP_USER" ]] || { echo "Run this as $APP_USER, without sudo." >&2; exit 1; }
cd "$APP_HOME"
exec "$APP_HOME/venv/bin/python" -m app.cli create-admin
