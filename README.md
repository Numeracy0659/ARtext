# mcp-fleet

A fleet of MCP servers that exists only while a job runs, reachable the whole
time at one permanent HTTPS endpoint.

```
                      https://mmcp.<account>.workers.dev/f/<member>/mcp
                                        |
                                 Cloudflare Worker
                                 - bearer check (fail closed)
                                 - KV: fleet:host, 15 min TTL
                                        |
                                  cloudflared quick tunnel
                                        |
                                   Caddy :8080  (path -> member)
                                        |
   github-actions runner  ┌────────────┴────────────┐
                          core :8100  nmap :8101  fs :8102  mem :8103  fetch :8104
                          (all bound to 127.0.0.1, supervised by fleet/fleet.py)
```

The Worker is always up; the fleet behind it is not. A job registers its tunnel
host in KV and heartbeats every five minutes, so a dead job stops routing within
fifteen.

`fleet_online` reports that a lease exists, which outlives a cancelled job by up
to the TTL. `GET /health?probe=1` follows the lease through the tunnel and adds
`fleet_reachable`, which is the one to trust before sending real work.

## Endpoint

| path | purpose |
|---|---|
| `/health` | public: `fleet_lease` (a job registered), `fleet_bound`; add `?probe=1` for `fleet_reachable` |
| `/f/<member>/mcp` | streamable HTTP MCP for one member; needs the key |
| `/f/_register`, `/f/_unregister` | job registers its tunnel host; needs the key |
| `/p/<host>/<path>` | passthrough to an allow-listed domain; needs the key |

Auth is a single key, sent as `X-Proxy-Key: <key>` or `Authorization: Bearer <key>`.
The Worker strips it before proxying upstream. If `PROXY_KEY` is unset the
Worker denies everything rather than falling open.

```bash
curl -s https://<worker>/health
curl -X POST https://<worker>/f/nmap/mcp \
  -H "X-Proxy-Key: $MMCP_PROXY_KEY" \
  -H 'content-type: application/json' \
  -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'
```

## Run it

```bash
gh workflow run mcp.yml -f minutes=60          # whole fleet, one hour
gh workflow run mcp.yml -f minutes=30 -f only=nmap,fs
gh run watch
curl -s https://<worker>/health                # wait for fleet_online: true
```

Startup takes several minutes: tooling installs, then each member starts, then
the tunnel's DNS record has to appear at the edge. A quick tunnel can be handed
a name that never resolves, so `run.sh` waits on a public resolver and retries
with a fresh name; do not shorten that wait.

Stop early by cancelling the run. Nothing is left running.

## Members

`fleet/servers.yaml` is the single source of truth. Ports are assigned as
`port_base + index` over **enabled** servers, in file order, and every member
must listen on `127.0.0.1`. `transport: http` means "reachable after a
handshake"; a bare `tools/list` is not a valid check for any spec-compliant
server.

| member | package | notes |
|---|---|---|
| `core` | `fleet/mcp_server.py` | canary: echo, whoami, progress (streams), long_task |
| `nmap` | `gc-nmap-mcp@1.1.2` | needs `NMAP_PATH`; scans whatever the runner can reach |
| `fs` | `@modelcontextprotocol/server-filesystem@2.6.0` | confined to `/tmp/fleet-fs` |
| `mem` | `@modelcontextprotocol/server-memory@2.2.4` | state in `/tmp/fleet-mem.json` |
| `fetch` | `mcp-server-fetch==2026.12.25` | SSRF guard on: refuses loopback and link-local |

Python servers are bridged from stdio by `supergateway --outputTransport
streamableHttp`. Always pass `--host 127.0.0.1`: supergateway binds all
interfaces by default.

### Shards

One job carrying thirty servers is one slow start and one blast radius. A job can
instead claim a named shard, which gives it its own tunnel, its own lease and its
own keepalive chain:

```bash
gh workflow run mcp.yml -f shard=a -f only=core,nmap -f minutes=350
gh workflow run mcp.yml -f shard=b -f only=fs,mem,fetch,think -f minutes=350
```

Shards run in parallel (the concurrency group is per shard), so their tunnels and
startups do not queue behind each other. Endpoints carry the shard:

```
https://<worker>/s/<shard>/f/<member>/mcp
https://<worker>/s/<shard>/f/health
```

`/f/<member>/mcp` keeps using the default shard, so a single-job fleet needs no
shard name. `GET /shards` lists which shards currently hold a lease. Roughly
eight to twelve members per shard keeps startup short and a failure contained.

## Keeping it up

By default a run lives as long as its `minutes` input and then stops. To keep the
fleet up without dispatching by hand, set the repository variable
`FLEET_KEEPALIVE=on`:

```bash
gh variable set FLEET_KEEPALIVE --body on --repo Numeracy0659/ARtext
```

Each run then dispatches its successor as it finishes, so coverage is continuous
while every individual job stays under the six-hour ceiling. A cancelled run does
not hand off, so cancelling still means "take it down", and a six-hourly schedule
restarts the chain if a link breaks. Unset the variable to go back to on-demand.

The endpoint stays constant through all of this; only the tunnel behind it
changes. Expect a short gap of a few minutes at each hand-off while the new job
starts and its tunnel resolves.

## Adding a member

1. Add an entry to `fleet/servers.yaml`, pinning the version.
2. Create anything it needs in `fleet/run.sh` (a directory, an env var).
3. Start it locally with `python3 fleet/fleet.py --manifest fleet/servers.yaml`.
4. Check it the way a client would:
   `fleet/client_check.py --url http://127.0.0.1:<port>/mcp`
5. Dispatch. The member is reachable at `/f/<name>/mcp` with no Worker change.

## Reporting endpoints

`fleet/endpoints.py` writes the sheet you hand to a client. It probes every member
on every shard with the SDK, so a row appears only if a real handshake succeeded:

```bash
fleet/endpoints.py --worker https://<worker> --key "$MMCP_PROXY_KEY" --with-key
# -> endpoints/endpoints.md  and  endpoints/endpoints.json
```

`--with-key` embeds the key so the file is directly usable; leave it off for
anything committed. `endpoints/` is gitignored for that reason.

`fleet/share.py` serves one file at an unguessable path for a fixed number of
fetches and then exits, so a link can be handed out without leaving the file up:

```bash
fleet/share.py --file endpoints/endpoints.md --port 12000 --uses 2
```

## Verify

```bash
fleet/client_check.py --url http://127.0.0.1:8102/mcp --tool list_directory --args '{"path":"/tmp/fleet-fs"}'
fleet/client_check.py --url https://<worker>/f/fs/mcp --header "X-Proxy-Key: $MMCP_PROXY_KEY"
fleet/doctor.py --worker https://<worker> --key "$MMCP_PROXY_KEY" --manifest fleet/servers.yaml --local
```

`client_check.py` drives the real client sequence (initialize, session id,
tools/list, calls, progress) through whatever edge sits in front, and exits
non-zero on the first failure, so it gates the workflow. A hand-rolled
`tools/list` proves only that something answers.

## Rotating the key

The key lives in two places and they must change together: the Worker secret
`PROXY_KEY` (what clients send) and the repo secret `MMCP_PROXY_KEY` (what Caddy
requires and what the Worker forwards). Change only one and every request fails
closed — `401` at the Worker, or `403` at Caddy.

```bash
KEY=$(python3 -c 'import secrets;print(secrets.token_hex(24))')
# 1. Worker: what clients must present
curl -X PUT "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT/workers/scripts/mmcp/secrets" \
  -H "Authorization: Bearer $CF_TOKEN" -H 'content-type: application/json' \
  -d "{\"name\":\"PROXY_KEY\",\"text\":\"$KEY\",\"type\":\"secret_text\"}"
# 2. CI: what the fleet and Caddy use
gh secret set MMCP_PROXY_KEY --body "$KEY" --repo Numeracy0659/ARtext
# 3. restart, because Caddy builds its gate from the environment at startup
gh run cancel <current-run>; gh workflow run mcp.yml -f minutes=350
```

Expect about six minutes of failures between steps 1 and 3: the running job's
Caddy still holds the old value. Clients use the new key immediately after.

Neither value can be read back afterwards — GitHub and Cloudflare secrets are
write-only. Store the key wherever you keep credentials when you generate it.

## Security model

- Scope is the manifest. `nmap` will scan any host the runner can route to, and
  `fs` can write anywhere under `/tmp/fleet-fs`; the key is the only control, so
  enable the members an engagement needs with `-f only=`.
- One key for the whole fleet. Anyone holding it gets every member.
- Members share the runner's user and filesystem. This is process and network
  isolation, not a kernel boundary.
- The tunnel hostname is public (it is printed in the job log), so Caddy serves
  only requests carrying `X-Fleet-Auth`, which the Worker sets from `PROXY_KEY`;
  direct requests get `403`. Generating a Caddyfile without `FLEET_TOKEN`
  produces an open listener, which is fine only for a local run.
- `/p/` matches domain suffixes, so `*.workers.dev` and `*.trycloudflare.com`
  are reachable with the key. Narrow it if you do not need it.
- Member logs stay on the runner. The job prints a status table only, because
  tool output includes file contents and scan results.

## Layout

```
fleet/servers.yaml    manifest: members, ports, commands
fleet/fleet.py        starts members, readiness, restart watchdog
fleet/run.sh          the job: fleet -> caddy -> tunnel -> register -> supervise
fleet/gen_caddy.py    Caddyfile from the manifest (one path per member)
fleet/doctor.py       per-member check through the worker, local or remote
fleet/client_check.py SDK-based client check of any member
fleet/instabox.py     relay helpers for the alternative (instabox) path
worker/worker.mjs     the edge: auth, routing, KV registration, /p passthrough
worker/deploy.sh      API deploy (no wrangler needed)
infra/                tunnel and zone probes used while designing the edge
.agents/skills/       reusable procedures (see mcp-fleet-ops)
```
