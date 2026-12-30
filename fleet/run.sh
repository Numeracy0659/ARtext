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
# A named shard owns its own tunnel and lease; several shards run side by side.
SHARD="${SHARD:-}"
PREFIX="/f"
WORKER_BASE="$WORKER"
if [ -n "$SHARD" ]; then PREFIX="/s/$SHARD/f"; WORKER_BASE="$WORKER/s/$SHARD"; fi
LOG=/tmp/fleet
mkdir -p "$LOG" /tmp/fleet-fs

HOST=""
TUNNEL_PID=""
CADDY_PID=""

# A cancelled job is often killed before its cleanup runs, leaving a lease that
# points at a dead tunnel; clients would get 530. Clear this shard's lease at
# startup so the gap reads as an honest 503 until the new tunnel is up.
curl -s -X POST -H "X-Proxy-Key: $PROXY_KEY" -H 'content-type: application/json' \
  -d "{\"host\":\"\",\"shard\":\"$SHARD\"}" "$WORKER$PREFIX/_unregister" >/dev/null 2>&1 || true

cleanup() {
  echo "--- cleanup ---"
  curl -s -X POST -H "X-Proxy-Key: $PROXY_KEY" -H 'content-type: application/json' \
    -d "{\"host\":\"$HOST\",\"shard\":\"$SHARD\"}" "$WORKER$PREFIX/_unregister" >/dev/null 2>&1 || true
  [ -n "$TUNNEL_PID" ] && kill "$TUNNEL_PID" 2>/dev/null || true
  [ -n "$CADDY_PID" ] && kill "$CADDY_PID" 2>/dev/null || true
  pkill -f "fleet/fleet.py" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

register() {
  curl -fsS -X POST -H "X-Proxy-Key: $PROXY_KEY" -H 'content-type: application/json' \
    -d "{\"host\":\"$HOST\",\"shard\":\"$SHARD\"}" "$WORKER$PREFIX/_register" >/dev/null
}

resolves() {
  # Ask a public resolver first: a quick tunnel's edge record often appears
  # minutes after the name is assigned, and the runner's stub resolver keeps
  # serving the NXDOMAIN it cached.
  curl -s --max-time 10 -H 'accept: application/dns-json' \
    "https://cloudflare-dns.com/dns-query?name=$1&type=A" | grep -qE '"Status":\s*0' \
    || python3 -c 'import socket,sys; socket.gethostbyname(sys.argv[1])' "$1" 2>/dev/null
}

# A quick tunnel can register successfully and still be assigned a hostname that
# is NXDOMAIN for minutes or forever (cloudflared#1835); registering that name is
# what produces 530/1016 at the edge. Only publish a name that actually resolves.
# A quick tunnel can hold a name in DNS while its connection is dead, and
# Cloudflare then answers 530; the runner's own resolver also lags the edge. Only
# the edge knows what a client gets, and /p/<host>/<path> proxies to a host
# without touching any lease, so it is the honest test before advertising one.
edge_reaches() {
  [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 12 \
      -H "X-Proxy-Key: $PROXY_KEY" "$WORKER/p/$HOST/health")" = "200" ]
}

unregister_own() {
  curl -s -X POST -H "X-Proxy-Key: $PROXY_KEY" -H 'content-type: application/json' \
    -d "{\"host\":\"$HOST\",\"shard\":\"$SHARD\"}" \
    "$WORKER$PREFIX/_unregister" >/dev/null 2>&1 || true
}

start_tunnel() {
  local attempt
  for attempt in 1 2 3; do
    cloudflared tunnel --url "http://127.0.0.1:${EDGE_PORT:-18080}" --no-autoupdate > "$LOG/tunnel.log" 2>&1 &
    TUNNEL_PID=$!
    HOST=""
    for _ in $(seq 1 60); do
      HOST=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$LOG/tunnel.log" | head -1 | sed 's#https://##' || true)
      [ -n "$HOST" ] && break
      kill -0 "$TUNNEL_PID" 2>/dev/null || break
      sleep 1
    done
    if [ -z "$HOST" ]; then
      grep -qiE "429|too many requests" "$LOG/tunnel.log" 2>/dev/null \
        && echo "tunnel: quick tunnels rate-limited, backing off" \
        || echo "tunnel: no hostname assigned (attempt $attempt)"
    else
      echo "tunnel: $HOST assigned (attempt $attempt)"
      for _ in $(seq 1 60); do
        kill -0 "$TUNNEL_PID" 2>/dev/null || { echo "tunnel: cloudflared exited"; break; }
        if edge_reaches; then
          echo "tunnel: $HOST reachable through the edge"
          register && { echo "tunnel: registered"; return 0; }
        fi
        sleep 5
      done
      echo "tunnel: $HOST never became reachable, discarding it for a fresh name"
    fi
    kill "$TUNNEL_PID" 2>/dev/null || true
    wait "$TUNNEL_PID" 2>/dev/null || true
    sleep 30
  done
  return 1
}

python3 fleet/fleet.py --manifest fleet/servers.yaml --only "$ONLY" --log "$LOG" --timeout 120 &
for _ in $(seq 1 600); do
  [ -f "$LOG/ready" ] && break
  [ -f "$LOG/failed" ] && { echo "fleet failed to start"; exit 1; }
  sleep 1
done
[ -f "$LOG/ready" ] || { echo "timeout waiting for fleet"; exit 1; }

FLEET_TOKEN="$PROXY_KEY" python3 fleet/gen_caddy.py --manifest fleet/servers.yaml --only "$ONLY" --out "$LOG/Caddyfile"
caddy run --config "$LOG/Caddyfile" --adapter caddyfile > "$LOG/caddy.log" 2>&1 &
CADDY_PID=$!
for _ in $(seq 1 30); do
  curl -fsS -H "X-Fleet-Auth: $PROXY_KEY" "http://127.0.0.1:${EDGE_PORT:-18080}/health" >/dev/null 2>&1 && break
  sleep 1
done

start_tunnel || { echo "no tunnel URL"; tail -30 "$LOG/tunnel.log"; exit 1; }

echo "--- verifying through the worker (tunnel DNS can lag at first) ---"
for _ in $(seq 1 24); do
  code=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Proxy-Key: $PROXY_KEY" \
    -H "User-Agent: fleet-run/1.0" "$WORKER$PREFIX/health" || true)
  [ "$code" = "200" ] && { echo "verified: $PREFIX/health -> 200"; break; }
  echo "  $PREFIX/health -> $code, retrying"
  sleep 5
done

python3 fleet/doctor.py --worker "$WORKER_BASE" --key "$PROXY_KEY" \
  --manifest fleet/servers.yaml --only "$ONLY"

END=$((SECONDS + MINUTES * 60))
TICK=0
MISSES=0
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
    if edge_reaches; then
      MISSES=0
      register && echo "heartbeat: alias refreshed for $HOST" || echo "heartbeat: refresh failed"
    else
      MISSES=$((MISSES + 1))
      echo "watchdog: $HOST unreachable through the worker ($MISSES)"
      if [ "$MISSES" -ge 3 ]; then
        echo "watchdog: replacing the tunnel"
        MISSES=0
        kill "$TUNNEL_PID" 2>/dev/null || true
      fi
    fi
  fi
done

echo "--- fleet window closed ---"
