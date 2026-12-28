#!/usr/bin/env bash
# Public URL from an InstaBox published port, with the CI runner dialling out.
#
# The runner has no inbound port, so it opens an outbound WebSocket to a
# long-lived machine and asks that machine to listen on its behalf. SSH remote
# forwarding cannot do this -- InstaBox SSH excludes it -- and raw TCP publishing
# is preview, so the uplink is chisel over the published HTTPS port.
#
# Machine side, once (survives reboots via /data and systemd):
#   chisel server --port 9001 --reverse --auth "$CHISEL_AUTH"
#   # 9001 = control (published public, chisel-authenticated)
#   # 9002 = data    (published private, so the edge checks an ibp_ token itself)
#
# Runner side, every run:
#   IB_CONTROL_URL=https://9001-<machine>.instabox.tech \
#   IB_AUTH=<CHISEL_AUTH> IB_DATA_PORT=9002 LOCAL_PORT=8080 fleet/relay.sh
#
# Verified locally: chisel preserves POST streaming (events arrive every 0.5s,
# spread 2.5s), so MCP progress is not held back by this hop.
set -euo pipefail

: "${IB_CONTROL_URL:?set IB_CONTROL_URL to the published control URL}"
: "${IB_AUTH:?set IB_AUTH to the chisel server secret}"
IB_DATA_PORT="${IB_DATA_PORT:-9002}"
LOCAL_PORT="${LOCAL_PORT:-8080}"
CHISEL="${CHISEL:-chisel}"

command -v "$CHISEL" >/dev/null || {
  echo "relay: $CHISEL not found. Download the static binary:" >&2
  echo "  curl -fsSL https://github.com/jpillora/chisel/releases/download/v1.10.1/chisel_1.10.1_linux_amd64.gz | gunzip > /usr/local/bin/chisel && chmod +x /usr/local/bin/chisel" >&2
  exit 1
}

echo "relay: $IB_CONTROL_URL -> remote $IB_DATA_PORT -> local $LOCAL_PORT"
for attempt in 1 2 3 4 5; do
  # chisel keeps its own backoff while the connection is alive; this loop only
  # covers the process dying outright (bad auth, DNS, a killed session).
  # Flags must come before the server URL: chisel reads every argument after the
  # first remote as another remote, so a trailing --auth becomes a port spec.
  if "$CHISEL" client --auth "$IB_AUTH" --keepalive 10s \
      "$IB_CONTROL_URL" "R:$IB_DATA_PORT:127.0.0.1:$LOCAL_PORT"; then
    echo "relay: exited cleanly"
    exit 0
  fi
  echo "relay: chisel exited, retry $attempt" >&2
  sleep $((attempt * 5))
done
echo "relay: giving up after 5 attempts" >&2
exit 1
