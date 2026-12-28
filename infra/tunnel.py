#!/usr/bin/env python3
"""Publish a fleet hostname through a named Cloudflare Tunnel, idempotently.

A named tunnel is what replaces the quick tunnel: a stable hostname, real SSE
streaming, no per-run DNS gap and no per-IP creation limit. It needs a zone,
which is why the delegation step is printed rather than performed -- only the
owner can add NS records at the parent.

    # 1. create the delegated zone and read back the nameservers to hand over
    infra/tunnel.py --zone mcp.instabox.tech

    # 2. after the NS records exist at the parent and the zone is active
    infra/tunnel.py --zone mcp.instabox.tech --hostname fleet.mcp.instabox.tech \
                    --service http://localhost:8080 --apply

The second run is safe to repeat: it reuses an existing tunnel, only rewrites
the ingress config when it differs, and only creates a missing DNS record.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from zones import call, fail, find_zone, normalize, resolve_account  # noqa: E402

CATCH_ALL = {"service": "http_status:404"}


def find_tunnel(api, token, account_id, name):
    res = call(api, token, "GET", f"/accounts/{account_id}/cfd_tunnel?name={name}&is_deleted=false")
    if not res.get("success"):
        fail(res, f"listing tunnels named {name}")
    for tunnel in res.get("result") or []:
        if tunnel.get("name") == name and not tunnel.get("deleted_at"):
            return tunnel
    return None


def create_tunnel(api, token, account_id, name):
    res = call(api, token, "POST", f"/accounts/{account_id}/cfd_tunnel",
               {"name": name, "config_src": "cloudflare"})
    if not res.get("success"):
        fail(res, f"creating tunnel {name}")
    return res["result"]


def tunnel_token(api, token, account_id, tunnel_id):
    res = call(api, token, "GET", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/token")
    if not res.get("success"):
        fail(res, "fetching the tunnel token")
    return res["result"]


def desired_ingress(hostname, service):
    return [{"hostname": hostname, "service": service, "originRequest": {}}, CATCH_ALL]


def current_ingress(api, token, account_id, tunnel_id):
    res = call(api, token, "GET", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations")
    if not res.get("success"):
        return []
    return ((res.get("result") or {}).get("config") or {}).get("ingress") or []


def same_ingress(have, want):
    def norm(rules):
        return [{k: v for k, v in r.items() if k in ("hostname", "service")} for r in rules]
    return norm(have) == norm(want)


def put_ingress(api, token, account_id, tunnel_id, rules):
    res = call(api, token, "PUT", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations",
               {"config": {"ingress": rules}})
    if not res.get("success"):
        fail(res, "updating the tunnel ingress")


def find_dns(api, token, zone_id, name):
    res = call(api, token, "GET", f"/zones/{zone_id}/dns_records?name={name}")
    if not res.get("success"):
        fail(res, f"listing DNS records for {name}")
    return (res.get("result") or [None])[0]


def create_dns(api, token, zone_id, name, tunnel_id):
    res = call(api, token, "POST", f"/zones/{zone_id}/dns_records",
               {"type": "CNAME", "proxied": True, "name": name,
                "content": f"{tunnel_id}.cfargotunnel.com"})
    if not res.get("success"):
        fail(res, f"creating the CNAME for {name}")
    return res["result"]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zone", required=True, help="zone to publish under, e.g. mcp.instabox.tech")
    ap.add_argument("--hostname", help="hostname to publish; defaults to the zone apex")
    ap.add_argument("--service", default="http://localhost:8080")
    ap.add_argument("--tunnel", default="fleet")
    ap.add_argument("--account-id", default=os.environ.get("CLOUDFLARE_ACCOUNT_ID"))
    ap.add_argument("--token-env", default="CLOUDFLARE_API_TOKEN")
    ap.add_argument("--api-base", default="https://api.cloudflare.com/client/v4", help=argparse.SUPPRESS)
    ap.add_argument("--apply", action="store_true", help="write changes; without it, report only")
    a = ap.parse_args()

    token = os.environ.get(a.token_env, "")
    if not token:
        sys.exit(f"error: ${a.token_env} is empty; needs Cloudflare Tunnel:Edit and DNS:Edit")

    zone_name = normalize(a.zone)
    hostname = normalize(a.hostname or zone_name)
    if not hostname.endswith("." + zone_name) and hostname != zone_name:
        sys.exit(f"error: {hostname} is not inside {zone_name}")

    account_id = resolve_account(a.api_base, token, a.account_id)

    zone = find_zone(a.api_base, token, zone_name)
    if zone is None:
        if not a.apply:
            sys.exit(f"{zone_name}: zone absent. Re-run with --apply to create it, "
                     "then delegate these nameservers at the parent zone.")
        zone = call(a.api_base, token, "POST", "/zones",
                    {"name": zone_name, "account": {"id": account_id}, "type": "full"})
        if not zone.get("success"):
            fail(zone, f"creating zone {zone_name}")
        zone = zone["result"]
        print(f"{zone_name}: zone created")
    print(f"{zone_name}: status={zone.get('status')} id={zone.get('id')}")

    ns = zone.get("name_servers") or []
    if zone.get("status") != "active":
        print("\nDelegate this zone at the parent before publishing anything:")
        for server in ns:
            print(f"  {zone_name}.  NS  {server}")
        print("The parent is your registrar or the zone above it. Nothing resolves until then.")
        if ns:
            print()

    if not a.apply:
        print("report only; re-run with --apply to create the tunnel, ingress and CNAME")
        return

    tunnel = find_tunnel(a.api_base, token, account_id, a.tunnel) or \
        create_tunnel(a.api_base, token, account_id, a.tunnel)
    print(f"tunnel: {tunnel['name']} id={tunnel['id']} status={tunnel.get('status')}")

    want = desired_ingress(hostname, a.service)
    if same_ingress(current_ingress(a.api_base, token, account_id, tunnel["id"]), want):
        print(f"ingress: already routes {hostname} -> {a.service}")
    else:
        put_ingress(a.api_base, token, account_id, tunnel["id"], want)
        print(f"ingress: {hostname} -> {a.service}")

    record = find_dns(a.api_base, token, zone["id"], hostname)
    if record:
        print(f"dns: {hostname} already {record.get('type')} {record.get('content')}")
    else:
        record = create_dns(a.api_base, token, zone["id"], hostname, tunnel["id"])
        print(f"dns: {hostname} CNAME -> {tunnel['id']}.cfargotunnel.com (proxied)")

    print("\nRun the connector with this token (it is a credential):")
    print("  cloudflared tunnel run --token " + tunnel_token(a.api_base, token, account_id, tunnel["id"]))
    print(f"\nPublic URL: https://{hostname}")


if __name__ == "__main__":
    main()
