#!/usr/bin/env bash
set -Eeuo pipefail
APP_HOME=/opt/msa-helpdesk-demo
DATA_HOME=/var/lib/msa-helpdesk-demo
LOG_HOME=/var/log/msa-helpdesk-demo
ENV_FILE=/etc/msa-helpdesk-demo.env
PORT=18765
RUN_DIR="$APP_HOME/run"

[[ -r "$ENV_FILE" ]] || { echo "Run setup-demo.sh first." >&2; exit 1; }
set -a; . "$ENV_FILE"; set +a
[[ "$(id -un)" == "$APP_USER" ]] || { echo "Run this as $APP_USER, without sudo." >&2; exit 1; }
mkdir -p "$RUN_DIR" "$LOG_HOME"
exec 9>"$RUN_DIR/start.lock"
flock -n 9 || { echo "A start/stop operation is already running." >&2; exit 1; }

matches_pid() {
  local pid="$1" expected="$2" cmd
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
  cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
  [[ "$cmd" == *"$expected"* ]]
}

APP_EXPECT="-m uvicorn app.main:app --host 127.0.0.1 --port $PORT"
TUNNEL_EXPECT="tunnel --no-autoupdate --url http://127.0.0.1:$PORT"

if [[ -f "$RUN_DIR/app.pid" ]] && matches_pid "$(cat "$RUN_DIR/app.pid")" "$APP_EXPECT"; then
  APP_PID="$(cat "$RUN_DIR/app.pid")"
else
  rm -f "$RUN_DIR/app.pid"
  if ss -ltnH "sport = :$PORT" | grep -q .; then
    echo "Port $PORT is occupied by a process not owned by this demo. Refusing to touch it." >&2
    exit 1
  fi
  nohup "$APP_HOME/venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" \
    --proxy-headers --forwarded-allow-ips=127.0.0.1 >> "$LOG_HOME/app.log" 2>&1 < /dev/null &
  APP_PID=$!
  printf '%s\n' "$APP_PID" > "$RUN_DIR/app.pid"
fi

ready=0
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/api/v1/health" >/dev/null 2>&1; then ready=1; break; fi
  if ! kill -0 "$APP_PID" 2>/dev/null; then break; fi
  sleep 1
done
if (( ! ready )); then
  echo "Helpdesk did not become healthy. Check $LOG_HOME/app.log" >&2
  exit 1
fi

TUNNEL_REUSED=0
if [[ -f "$RUN_DIR/tunnel.pid" ]] && matches_pid "$(cat "$RUN_DIR/tunnel.pid")" "$TUNNEL_EXPECT"; then
  TUNNEL_PID="$(cat "$RUN_DIR/tunnel.pid")"
  TUNNEL_REUSED=1
else
  rm -f "$RUN_DIR/tunnel.pid"
  touch "$LOG_HOME/cloudflared.log"
  TUNNEL_LOG_START=$(( $(wc -c < "$LOG_HOME/cloudflared.log") + 1 ))
  nohup cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" \
    >> "$LOG_HOME/cloudflared.log" 2>&1 < /dev/null &
  TUNNEL_PID=$!
  printf '%s\n' "$TUNNEL_PID" > "$RUN_DIR/tunnel.pid"
fi

URL=""
for _ in $(seq 1 45); do
  if (( TUNNEL_REUSED )); then
    URL="$(cat "$RUN_DIR/public-url" 2>/dev/null || true)"
  else
    URL="$(tail -c +"$TUNNEL_LOG_START" "$LOG_HOME/cloudflared.log" 2>/dev/null | grep -Eo 'https://[[:alnum:]-]+\.trycloudflare\.com' | tail -n 1 || true)"
  fi
  [[ -n "$URL" ]] && break
  if ! kill -0 "$TUNNEL_PID" 2>/dev/null; then break; fi
  sleep 1
done
if [[ -z "$URL" ]]; then
  echo "App is healthy, but the Quick Tunnel URL was not detected. Check $LOG_HOME/cloudflared.log" >&2
  exit 1
fi
printf '%s\n' "$URL" > "$RUN_DIR/public-url"
echo "HELPDESK IS LIVE: $URL"
echo "Dashboard: $URL/trace.html (IT Support/Admin login required)"
echo "App log: $LOG_HOME/app.log"
echo "Tunnel log: $LOG_HOME/cloudflared.log"
echo "Stop both with: ./helpdesk-off.sh"
