#!/usr/bin/env python3
"""Write the endpoint sheet: every live member, verified through the Worker.

A member is only listed when a real client handshake succeeds through the public
URL, so the file states what was proven, not what was configured. Members that do
not answer on a shard are counted, not listed.

    pip install mcp pyyaml
    fleet/endpoints.py --worker https://<worker> --key "$MMCP_PROXY_KEY" \
        --manifest fleet/servers.yaml --out-dir endpoints
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import time
import urllib.request

import anyio
import yaml
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


def shards(worker: str, key: str) -> dict[str, str]:
    req = urllib.request.Request(
        f"{worker}/shards", headers={"X-Proxy-Key": key, "User-Agent": "endpoints/1.0"}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode()).get("shards", {})


async def probe(url: str, key: str, timeout: float, sem: asyncio.Semaphore) -> dict:
    started = time.time()
    async with sem:
        try:
            async with create_mcp_http_client(
                headers={"X-Proxy-Key": key, "User-Agent": "endpoints/1.0"}, timeout=timeout
            ) as client:
                async with streamable_http_client(url, http_client=client) as (read, write):
                    async with ClientSession(read, write) as session:
                        init = await session.initialize()
                        tools = await session.list_tools()
                        names = [t.name for t in tools.tools]
                        if not names:
                            raise RuntimeError("no tools advertised")
                        return {
                            "ok": True,
                            "server": init.server_info.name,
                            "version": init.server_info.version,
                            "protocol": str(init.protocol_version),
                            "tools": names,
                            "seconds": round(time.time() - started, 2),
                        }
        except Exception as err:  # a failure is data here, not a crash
            return {
                "ok": False,
                "error": f"{type(err).__name__}: {str(err)[:120]}",
                "seconds": round(time.time() - started, 2),
            }


async def collect(worker: str, key: str, members: list[str], leases: dict[str, str],
                  timeout: float, concurrency: int) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)
    jobs = []
    for shard in leases:
        prefix = f"/s/{shard}" if shard else ""
        for member in members:
            url = f"{worker}{prefix}/f/{member}/mcp"
            jobs.append((shard, member, url))
    results = await asyncio.gather(
        *(probe(url, key, timeout, sem) for _, _, url in jobs)
    )
    return [
        {"shard": shard, "member": member, "url": url, **res}
        for (shard, member, url), res in zip(jobs, results)
    ]


def sheet(worker: str, rows: list[dict], leases: dict[str, str], stamp: str,
          key: str = "") -> str:
    live = [r for r in rows if r["ok"]]
    out = [
        "# MCP fleet — live endpoints",
        "",
        f"Generated {stamp} · worker `{worker}` · "
        f"{len(leases)} shard(s) · {len(live)} endpoint(s) verified with a real client handshake.",
        "",
        "Every row below answered `initialize` and `tools/list` through the public URL,",
        "using the same streamable-HTTP client an MCP client uses. Nothing here is",
        "copied from configuration.",
        "",
        "## Connect",
        "",
        "Send the key on every request:",
        "",
        "```",
        f"X-Proxy-Key: {key or '<key>'}",
        "```",
        "",
        "Client config (paste into any client that supports streamable HTTP):",
        "",
        "```json",
        json.dumps({
            "mcpServers": {
                r["member"] if r["shard"] == "" else f'{r["member"]}-{r["shard"]}': {
                    "type": "http",
                    "url": r["url"],
                    "headers": {"X-Proxy-Key": key or "<key>"},
                }
                for r in live
            }
        }, indent=2),
        "```",
        "",
    ]
    for shard in sorted(leases):
        rows_here = [r for r in live if r["shard"] == shard]
        title = f"shard `{shard}`" if shard else "default shard (`/f/…`)"
        out += [f"## {title}", ""]
        if not rows_here:
            out += ["No member answered on this shard at generation time.", ""]
            continue
        out += ["| member | endpoint | server | tools | ms |", "|---|---|---|---|---|"]
        for r in sorted(rows_here, key=lambda x: x["member"]):
            tools = ", ".join(r["tools"][:6]) + ("…" if len(r["tools"]) > 6 else "")
            out.append(
                f"| `{r['member']}` | `{r['url']}` | {r['server']} {r['version']} | "
                f"{tools} | {int(r['seconds'] * 1000)} |"
            )
        out.append("")
    out += [
        "## Notes",
        "",
        "- A member is listed only on the shards where it is deployed; it is absent,",
        "  not broken, everywhere else.",
        "- The endpoint never changes; the tunnel behind it is replaced when a job is",
        "  handed off, so a request can briefly return `503` while a shard reboots.",
        "- `503` means the shard has no live tunnel; `401` means the key is wrong.",
        "- Keys and endpoints are credentials: share this file only with people who",
        "  should be able to call the fleet.",
        "",
    ]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--manifest", default="fleet/servers.yaml")
    ap.add_argument("--out-dir", default="endpoints")
    ap.add_argument("--timeout", type=float, default=45.0)
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--with-key", action="store_true",
                    help="embed the key, so the file is directly usable; do not commit it")
    args = ap.parse_args()

    worker = args.worker.rstrip("/")
    manifest = yaml.safe_load(pathlib.Path(args.manifest).read_text())
    members = [s["name"] for s in manifest["servers"] if s.get("enabled", True)]
    leases = shards(worker, args.key)
    if not leases:
        print("no shard holds a lease; nothing to report", flush=True)
        return 2

    stamp = args.stamp or time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    rows = anyio.run(collect, worker, args.key, members, leases, args.timeout,
                     args.concurrency)

    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    text = sheet(worker, rows, leases, stamp, args.key if args.with_key else "")
    (out_dir / "endpoints.md").write_text(text)
    (out_dir / "endpoints.json").write_text(json.dumps({
        "generated": stamp, "worker": worker,
        "shards": {k or "default": v for k, v in leases.items()},
        "endpoints": rows,
    }, indent=2))
    live = sum(1 for r in rows if r["ok"])
    print(f"{live} live endpoint(s) across {len(leases)} shard(s) -> {out_dir}/endpoints.md")
    return 0 if live else 1


if __name__ == "__main__":
    raise SystemExit(main())
