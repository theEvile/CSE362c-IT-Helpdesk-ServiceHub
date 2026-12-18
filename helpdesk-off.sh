#!/usr/bin/env bash
set -Eeuo pipefail
APP_HOME=/opt/msa-helpdesk-demo
ENV_FILE=/etc/msa-helpdesk-demo.env
RUN_DIR="$APP_HOME/run"
[[ -r "$ENV_FILE" ]] || { echo "Run setup-demo.sh first." >&2; exit 1; }
set -a; . "$ENV_FILE"; set +a
[[ "$(id -un)" == "$APP_USER" ]] || { echo "Run this as $APP_USER, without sudo." >&2; exit 1; }
mkdir -p "$RUN_DIR"
exec 9>"$RUN_DIR/start.lock"
flock -n 9 || { echo "A start/stop operation is already running." >&2; exit 1; }

stop_owned() {
  local file="$1" expected="$2" label="$3" pid cmd
  [[ -f "$file" ]] || { echo "$label: already stopped"; return 0; }
  pid="$(cat "$file")"
  if [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]]; then
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
    if [[ "$cmd" == *"$expected"* ]]; then
      kill -TERM "$pid" 2>/dev/null || true
      for _ in $(seq 1 10); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
      if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null || true; fi
      echo "$label: stopped"
    else
      echo "$label: PID identity did not match; left untouched" >&2
    fi
  else
    echo "$label: stale PID file cleaned"
  fi
  rm -f "$file"
}

stop_owned "$RUN_DIR/tunnel.pid" "tunnel --no-autoupdate --url http://127.0.0.1:18765" "Cloudflare tunnel"
stop_owned "$RUN_DIR/app.pid" "-m uvicorn app.main:app --host 127.0.0.1 --port 18765" "Helpdesk app"
rm -f "$RUN_DIR/public-url"
