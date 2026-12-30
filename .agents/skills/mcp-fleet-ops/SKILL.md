---
name: mcp-fleet-ops
description: >
  Operate, extend and verify the on-demand MCP fleet that this repository runs:
  a pinned set of MCP servers started inside a GitHub Actions job and published
  through a permanent Cloudflare Worker alias at /f/<member>/mcp. Use when
  starting or stopping the fleet, adding or removing a member server, checking
  that a member really works through the public endpoint, rotating or recovering
  the proxy key, or diagnosing a job whose fleet never came online.
---

# Operating the MCP fleet

The Worker is permanent; the servers are not. Everything below assumes this
repository and its workflow `mcp.yml`.

## Invariants

Check these before changing anything. Breaking one usually shows up as a silent
`503` rather than an error.

1. `fleet/servers.yaml` is the only place members are defined. Ports are
   `port_base + index` over enabled members, in file order.
2. Every member listens on `127.0.0.1`. `supergateway` binds every interface
   unless you pass `--host 127.0.0.1`.
3. A member is verified by a client handshake, never by a bare `tools/list`:
   spec-compliant servers reject a request with no session.
4. The Worker denies when `PROXY_KEY` is unset. Never restore the old
   `ok: !env.PROXY_KEY` behaviour.
5. `fleet:host` in KV has a 15-minute TTL; `run.sh` heartbeats every 5 minutes.
   If the alias is `503` while the job is alive, the heartbeat is the first
   suspect. A lease also outlives a cancelled job, so `fleet_online` alone does
   not mean reachable: use `/health?probe=1`.
7. Each job may claim a `shard`: its own KV lease (`fleet:host:<shard>`), its own
   tunnel, its own concurrency group, and endpoints under `/s/<shard>/f/*`. Use
   shards to carry more members than one job should, and to contain failures.
   `GET /shards` lists live leases.
8. Runs chain through the hand-off step, which needs `permissions: actions: write`
   and the repository variable `FLEET_KEEPALIVE=on`. A cancelled run deliberately
   does not hand off. Without the variable the fleet is on-demand only, and the
   endpoint answers `503` once the last run's lease expires.
9. Caddy admits only requests carrying `X-Fleet-Auth`, which the Worker sets
   from `PROXY_KEY`. The tunnel hostname is public, so a Caddyfile built
   without `FLEET_TOKEN` is an unauthenticated way in. Check it with a direct
   request: `403` is correct.
6. Member logs carry tool output. They stay on the runner; the job prints a
   status table and deletes the logs.

## Start and stop

```bash
gh workflow run mcp.yml -f minutes=60                    # all enabled members
gh workflow run mcp.yml -f minutes=30 -f only=nmap,fs     # subset
curl -s https://<worker>/health                          # wait for fleet_online: true
gh run cancel <run-id>                                   # stop: nothing survives the job
```

Startup is minutes, not seconds: tooling install, member start, then tunnel DNS
at the edge. A quick tunnel may be handed a name that never resolves, so `run.sh`
checks a public resolver and retries with a new name. Do not shorten that wait
to feel faster.

## Verify a member

Local first, then through the edge. Both use the same client code, so a local
pass with a remote failure points at the edge, not at the server.

```bash
python3 fleet/fleet.py --manifest fleet/servers.yaml          # local, all members
fleet/client_check.py --url http://127.0.0.1:8101/mcp          # handshake + tools
fleet/client_check.py --url https://<worker>/f/nmap/mcp \
  --header "X-Proxy-Key: $MMCP_PROXY_KEY" \
  --tool do-nmap --args '{"target":"127.0.0.1","nmap_args":"-sT -Pn -n -p 8100-8104"}'
fleet/doctor.py --worker https://<worker> --key "$MMCP_PROXY_KEY" \
  --manifest fleet/servers.yaml --local
```

Report evidence, not intent. "Handshake ok, `tools/list` returned `do-nmap`,
scan returned five open ports" is a verification; "the member is enabled" is not.

Expect these refusals and treat them as passes:

| check | expected |
|---|---|
| `fs` read `/etc/passwd` or `../../etc/shadow` | `Access denied - path outside allowed directories` |
| `fetch` any loopback or `169.254.169.254` | `not a public address` |
| any member without the key | `401` |
| `tools/list` with a forged `mcp-session-id` | `400` |

## Add a member

1. Pin a version in `fleet/servers.yaml`. Prefer the official package and check
   the registry name carefully: npm and PyPI both carry lookalikes, and
   abandoned npm names get re-registered (`mcp-server-fetch` on npm is such a
   case; the real one is on PyPI).
2. Create what it needs in `fleet/run.sh` before `fleet.py` starts (directory,
   env var, `MEMORY_FILE_PATH`, `NMAP_PATH`, ...).
3. Run it locally and confirm the tool list plus one real call.
4. Dispatch and repeat the remote checks. No Worker change is needed.

## Rotate or recover the key

Cloudflare never returns a secret, so a lost `PROXY_KEY` is replaced, not
recovered.

```bash
python3 -c "import secrets;print(secrets.token_hex(24))"      # new key
curl -X PUT "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT/workers/scripts/mmcp/secrets" \
  -H "Authorization: Bearer $CF_API_TOKEN" -H 'content-type: application/json' \
  -d "{\"name\":\"PROXY_KEY\",\"text\":\"$NEW\",\"type\":\"secret_text\"}"
# then set MMCP_PROXY_KEY in the repo, sealed to the repo public key
```

Verify with the oracle: right key `503` while the fleet is down, wrong key
`401`. That distinction confirms the secret took effect without a running job.

## Diagnose "the alias is down"

Work in this order; each step rules out one layer.

1. `/health?probe=1`: `fleet_bound` false means the KV binding is missing from
   the deploy; a lease with `fleet_reachable: false` means a dead job's lease
   has not expired yet, or the tunnel is gone.
2. Is the run alive? `gh run view <id>`; a failed `run fleet` usually means the
   tunnel never resolved.
3. KV `fleet:host` (namespace `mmcp-fleet`). Empty with a live job means
   registration never happened - read the tunnel step output.
4. Job log: the fleet step prints `start`, `health`, `tunnel: ... assigned`,
   `tunnel: ... resolves in DNS`, `verified: /f/health -> 200`. The first line
   that stops appearing names the layer.
5. `401` at the edge while the fleet is up means the job's key and the Worker's
   key disagree - rotate one to match.

## Boundaries

- Scope is the manifest, and one key reaches every member in it. Start only the
  subset an engagement needs.
- Never add `--allow-private-ips` to `fetch` to make a test pass; that turns the
  member into an internal proxy.
- Do not add process masquerading, scrubbing of the platform's audit trail, or
  rate-limit evasion to this fleet. It hides the work from the party paying for
  the runner, which is not a trade this repository makes.
