#!/usr/bin/env python3
"""Provision Cloudflare zones idempotently.

Creating a zone does not make it live. Cloudflare assigns a nameserver pair and
the zone stays `pending` until the registrar delegates the domain to that pair;
only then can a named tunnel or any other hostname on it resolve. This tool
never creates anything without --create, and always prints the delegation step
it cannot perform for you.

    python3 infra/zones.py --domain example.com                    # report only
    python3 infra/zones.py --domain example.com --create           # create, print NS
    python3 infra/zones.py --domain example.com --wait 3600        # poll until active

Exit codes: 0 all zones active, 2 at least one zone still pending, 1 API error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

DEFAULT_API = "https://api.cloudflare.com/client/v4"
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def call(api, token, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        api + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "User-Agent": "fleet-zone-admin/1.0",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return json.loads(raw)
        except ValueError:
            return {"success": False, "errors": [{"code": e.code, "message": raw[:200]}]}
    except urllib.error.URLError as e:
        return {"success": False, "errors": [{"code": 0, "message": str(e.reason)}]}


def fail(res, what):
    detail = ", ".join(
        f"{e.get('code')}: {e.get('message')}" for e in (res.get("errors") or [])
    ) or json.dumps(res)[:300]
    print(f"error: {what}: {detail}", file=sys.stderr)
    sys.exit(1)


def normalize(domain):
    d = domain.strip().lower().rstrip(".")
    d = re.sub(r"^https?://", "", d).split("/")[0]
    if not DOMAIN_RE.match(d):
        sys.exit(f"error: {domain!r} is not a registrable domain name")
    return d


def resolve_account(api, token, explicit):
    if explicit:
        return explicit
    res = call(api, token, "GET", "/accounts?per_page=50")
    if not res.get("success"):
        fail(res, "listing accounts (pass --account-id to skip discovery)")
    accounts = res.get("result") or []
    if len(accounts) == 1:
        return accounts[0]["id"]
    if not accounts:
        sys.exit("error: this token can see no accounts; check its scope")
    listing = "\n".join(f"  {a['id']}  {a.get('name')}" for a in accounts)
    sys.exit(f"error: token sees several accounts, pass --account-id:\n{listing}")


def find_zone(api, token, name):
    res = call(api, token, "GET", "/zones?name=" + name)
    if not res.get("success"):
        fail(res, f"looking up {name}")
    for zone in res.get("result") or []:
        if zone.get("name") == name:
            return zone
    return None


def create_zone(api, token, name, account_id):
    res = call(api, token, "POST", "/zones",
               {"name": name, "account": {"id": account_id}, "type": "full"})
    if not res.get("success"):
        fail(res, f"creating {name}")
    return res["result"]


def recheck(api, token, zone_id):
    res = call(api, token, "POST", f"/zones/{zone_id}/activation_check")
    return res.get("success", False)


def wait_active(api, token, zone, seconds, interval=15):
    deadline = time.time() + seconds
    while zone.get("status") != "active" and time.time() < deadline:
        time.sleep(interval)
        res = call(api, token, "GET", f"/zones/{zone['id']}")
        if res.get("success"):
            zone = res["result"]
        print(f"  status={zone.get('status')} ({int(deadline - time.time())}s left)")
    return zone


def describe(zone):
    ns = zone.get("name_servers") or []
    print(f"  id:      {zone.get('id')}")
    print(f"  status:  {zone.get('status')}")
    if ns:
        print(f"  ns:      {', '.join(ns)}")
    return ns


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--domain", action="append", required=True, metavar="NAME")
    ap.add_argument("--account-id", default=os.environ.get("CLOUDFLARE_ACCOUNT_ID"))
    ap.add_argument("--token-env", default="CLOUDFLARE_API_TOKEN")
    ap.add_argument("--api-base", default=DEFAULT_API, help=argparse.SUPPRESS)
    ap.add_argument("--create", action="store_true", help="create zones that are absent")
    ap.add_argument("--recheck", action="store_true", help="ask Cloudflare to re-verify delegation")
    ap.add_argument("--wait", type=int, default=0, metavar="SECONDS")
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args()

    token = os.environ.get(args.token_env, "")
    if not token:
        sys.exit(f"error: ${args.token_env} is empty; a zone-scoped token needs Zone:Edit")

    account_id = resolve_account(args.api_base, token, args.account_id)
    report, pending = [], 0

    for raw in args.domain:
        name = normalize(raw)
        zone = find_zone(args.api_base, token, name)

        if zone is None:
            if not args.create:
                print(f"{name}: absent (re-run with --create to add it)")
                report.append({"name": name, "status": "absent"})
                pending += 1
                continue
            zone = create_zone(args.api_base, token, name, account_id)
            print(f"{name}: created")

        if zone.get("status") == "pending" and args.recheck and recheck(args.api_base, token, zone["id"]):
            # activation_check can flip the zone, so report the fresh state.
            refreshed = call(args.api_base, token, "GET", f"/zones/{zone['id']}")
            if refreshed.get("success"):
                zone = refreshed["result"]

        if args.wait:
            zone = wait_active(args.api_base, token, zone, args.wait)

        print(f"{name}:")
        ns = describe(zone)
        report.append({"name": name, "status": zone.get("status"),
                       "id": zone.get("id"), "name_servers": ns})
        if zone.get("status") != "active":
            pending += 1

    if pending:
        print("\nNot live yet. At your registrar, point the domain at the nameservers "
              "above, then re-run with --wait. Nothing on the zone resolves until then.")

    if args.as_json:
        print(json.dumps(report, indent=2))
    sys.exit(2 if pending else 0)


if __name__ == "__main__":
    main()
