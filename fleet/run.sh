#!/usr/bin/env bash
# Start the fleet, expose it through a Cloudflare quick tunnel, point the Worker
# alias at it, verify through the Worker, then supervise until MINUTES elapse.
#
# Quick tunnels drop without warning, so the tunnel and Caddy are watched and
# restarted, and the alias is re-registered as a heartbeat to refresh its TTL.
set -euo pipefail

WORKER="${WORKER:?WORKER required}"
PROXY_KEY="${PROXY_KEY:?PROXY_KEY required}"
MINUTES="${MINUTES:-120}"
ONLY="${ONLY:-}"
LOG=/tmp/fleet
mkdir -p "$LOG"

HOST=""
TUNNEL_PID=""
CADDY_PID=""

cleanup() {
  echo "--- cleanup ---"
  curl -s -X POST -H "X-Proxy-Key: $PROXY_KEY" "$WORKER/f/_unregister" >/dev/null 2>&1 || true
  [ -n "$TUNNEL_PID" ] && kill "$TUNNEL_PID" 2>/dev/null || true
  [ -n "$CADDY_PID" ] && kill "$CADDY_PID" 2>/dev/null || true
  pkill -f "fleet/fleet.py" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

register() {
  curl -fsS -X POST -H "X-Proxy-Key: $PROXY_KEY" -H 'content-type: application/json' \
    -d "{\"host\":\"$HOST\"}" "$WORKER/f/_register" >/dev/null
}

start_tunnel() {
  cloudflared tunnel --url http://127.0.0.1:8080 --no-autoupdate > "$LOG/tunnel.log" 2>&1 &
  TUNNEL_PID=$!
  HOST=""
  for _ in $(seq 1 60); do
    HOST=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$LOG/tunnel.log" | head -1 | sed 's#https://##' || true)
    [ -n "$HOST" ] && break
    kill -0 "$TUNNEL_PID" 2>/dev/null || break
    sleep 1
  done
  [ -n "$HOST" ] || return 1
  echo "tunnel: $HOST"
  register
}

python3 fleet/fleet.py --manifest fleet/servers.yaml --only "$ONLY" --log "$LOG" &
for _ in $(seq 1 90); do
  [ -f "$LOG/ready" ] && break
  [ -f "$LOG/failed" ] && { echo "fleet failed to start"; exit 1; }
  sleep 1
done
[ -f "$LOG/ready" ] || { echo "timeout waiting for fleet"; exit 1; }

python3 fleet/gen_caddy.py --manifest fleet/servers.yaml --only "$ONLY" --out "$LOG/Caddyfile"
caddy run --config "$LOG/Caddyfile" --adapter caddyfile > "$LOG/caddy.log" 2>&1 &
CADDY_PID=$!
for _ in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8080/health >/dev/null 2>&1 && break
  sleep 1
done

start_tunnel || { echo "no tunnel URL"; tail -30 "$LOG/tunnel.log"; exit 1; }

echo "--- verifying through the worker (tunnel DNS can lag at first) ---"
for _ in $(seq 1 24); do
  code=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Proxy-Key: $PROXY_KEY" \
    -H "User-Agent: fleet-run/1.0" "$WORKER/f/health" || true)
  [ "$code" = "200" ] && { echo "verified: /f/health -> 200"; break; }
  echo "  /f/health -> $code, retrying"
  sleep 5
done

python3 fleet/doctor.py --worker "$WORKER" --key "$PROXY_KEY" \
  --manifest fleet/servers.yaml --only "$ONLY"

END=$((SECONDS + MINUTES * 60))
TICK=0
while [ "$SECONDS" -lt "$END" ]; do
  sleep 30
  TICK=$((TICK + 1))

  if ! kill -0 "$CADDY_PID" 2>/dev/null; then
    echo "watchdog: caddy died, restarting"
    caddy run --config "$LOG/Caddyfile" --adapter caddyfile >> "$LOG/caddy.log" 2>&1 &
    CADDY_PID=$!
  fi

  if ! kill -0 "$TUNNEL_PID" 2>/dev/null; then
    echo "watchdog: tunnel died, restarting"
    start_tunnel || echo "watchdog: tunnel restart failed, will retry"
  elif [ $((TICK % 10)) -eq 0 ]; then
    register && echo "heartbeat: alias refreshed for $HOST" || echo "heartbeat: refresh failed"
  fi
done

echo "--- fleet window closed ---"
