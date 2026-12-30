# Fleet endpoints (verified 2026-12-30)

Base: `https://mmcp.second-brain-minop1098.workers.dev`
Auth: `X-Proxy-Key: <MMCP_PROXY_KEY>` on every request. The Worker rejects
unkeyed traffic before it reaches a shard.

Shards other than the default are addressed as `/s/<shard>/f/<member>/mcp`; the
default shard is `/f/<member>/mcp`.

## Verified live

| Member | Path | Tools |
|---|---|---|
| core | `/f/core/mcp` | 4 |
| nmap | `/f/nmap/mcp` | 1 |
| fs | `/f/fs/mcp` | 18 |
| mem | `/f/mem/mcp` | 9 |
| fetch | `/f/fetch/mcp` | 1 |
| think | `/f/think/mcp` | 1 |
| nmap (lane a) | `/s/a/f/nmap/mcp` | 1 |
| fs (lane b) | `/s/b/f/fs/mcp` | 18 |
| fetch (lane b) | `/s/b/f/fetch/mcp` | 1 |
| think (lane b) | `/s/b/f/think/mcp` | 1 |
| NetExec | `/s/redteam/f/netexec/mcp` | 5 |
| LazyOwn | `/s/redteam/f/lazyown/mcp` | 3 |
| Sliver | `/s/sliver/f/sliver/mcp` | 31 |
| Metasploit | `/s/msf/f/metasploit/mcp` | 12 |
| NimPlant | `/s/nimplant/f/nimplant/mcp` | 7 |
| Mythic | `/s/mythic/f/mythic/mcp` | 151 |

## Connecting a client

```json
{
  "mcpServers": {
    "sliver": {
      "type": "streamable-http",
      "url": "https://mmcp.second-brain-minop1098.workers.dev/s/sliver/f/sliver/mcp",
      "headers": { "X-Proxy-Key": "<MMCP_PROXY_KEY>" }
    }
  }
}
```

Verify any member without a client:

```bash
python3 fleet/client_check.py \
  --url https://mmcp.second-brain-minop1098.workers.dev/s/sliver/f/sliver/mcp \
  --header "X-Proxy-Key: $MMCP_PROXY_KEY"
```

## Members and how they are carried

| Member | Upstream | Bridge |
|---|---|---|
| NetExec, nmap, fs, mem, fetch, think, Sliver | MCP server on a shard port | none |
| Metasploit | MetasploitMCP (SSE, mcp 1.x in its own venv) | supergateway SSE to streamable HTTP |
| LazyOwn | `skills/lazyown_mcp.py` (stdio, from a checkout) | supergateway stdio to streamable HTTP |
| NimPlant | `fleet/nimplant_mcp.py` over the NimPlant REST API | none |
| Mythic | Mythic stack plus the Go MCP (`/mcp`) | none |

## Not deployed

- **AdaptixC2** — the server exposes a plugin (extender) API and a custom client
  connector, with no REST or JSON surface. Exposing it means writing a Go
  extender that implements the MCP protocol. That is a build, not a wiring job.
- **Cobalt Strike** — needs a licensed `cobaltstrike.jar`; the community
  MCP servers refuse to start without one.

## Operational notes

- Every shard is a GitHub Actions job behind a quick tunnel; the Worker routes by
  shard name. Runs hand off to the next run before the job cap, so the fleet stays
  up without a single long job.
- `cancel-in-progress: true` per shard: redeploying a lane replaces the old job
  instead of stacking a second one.
- Member logs are uploaded as `fleet-logs-<shard>` artifacts (3 day retention) and
  kept out of the job log.
- The edge listens on 18080; Mythic publishes 8080 on the host.
