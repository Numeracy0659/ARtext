#!/usr/bin/env python3
"""Publish the two ports a relayed fleet needs, idempotently.

The control port carries the outbound WebSocket from the CI runner and is
public but chisel-authenticated. The data port is private, so InstaBox itself
checks an `ibp_` token before a request reaches the machine -- which is where
the fleet's only credential check lives once Cloudflare is out of the path.

    INSTABOX_API_KEY=ibk_... fleet/instabox.py --machine dev --apply

Prints the URLs to hand to fleet/relay.sh and to clients. Re-running changes
nothing; a private port's token is shown once by the API, so it is printed at
publish time and must be stored then.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = os.environ.get("INSTABOX_API_BASE", "https://api.instabox.sh/v1")


def call(key, method, path, body=None, base=API):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
        headers={"X-API-Key": key, "Content-Type": "application/json",
                 "User-Agent": "fleet-instabox/1.0"})
    if method in ("POST", "DELETE"):
        req.add_header("Idempotency-Key", os.urandom(8).hex())
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"error": {"message": raw[:200]}}
        return e.code, payload


def list_ports(key, machine, base=API):
    st, d = call(key, "GET", f"/machines/{machine}/ports", base=base)
    if st != 200:
        raise SystemExit(f"error: listing ports: {st} {d.get('error', {})}")
    return {p.get("port"): p for p in (d.get("ports") or d.get("items") or d.get("result") or [])}


def publish(key, machine, port, access, name, base=API):
    st, d = call(key, "POST", f"/machines/{machine}/ports",
                 {"port": port, "access": access, "name": name}, base=base)
    if st not in (200, 201):
        raise SystemExit(f"error: publishing {port}: {st} {d.get('error', {})}")
    for candidate in (d.get("port"), d.get("result"), d):
        if isinstance(candidate, dict) and "url" in candidate:
            return candidate
    # The response shape is not documented for every status; the list is.
    return list_ports(key, machine, base).get(port, {})


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--machine", required=True, help="machine name or m_ id")
    ap.add_argument("--control-port", type=int, default=9001)
    ap.add_argument("--data-port", type=int, default=9002)
    ap.add_argument("--api-base", default=API, help=argparse.SUPPRESS)
    ap.add_argument("--apply", action="store_true", help="publish missing ports")
    a = ap.parse_args()

    key = os.environ.get("INSTABOX_API_KEY", "")
    if not key:
        sys.exit("error: $INSTABOX_API_KEY is empty")

    existing = list_ports(key, a.machine, a.api_base)
    wanted = [(a.control_port, "public", "fleet control (chisel)"),
              (a.data_port, "private", "fleet data (MCP)")]

    for port, access, name in wanted:
        have = existing.get(port)
        if have:
            print(f"{port}: already published as {have.get('access', '?')} {have.get('url', '')}")
            continue
        if not a.apply:
            print(f"{port}: not published (would be {access})")
            continue
        p = publish(key, a.machine, port, access, name, a.api_base)
        print(f"{port}: published {p.get('url', '')}")
        if p.get("tokenUrl"):
            print(f"{port}: private link (shown once, store it): {p['tokenUrl']}")

    if not a.apply:
        print("\nreport only; re-run with --apply to publish")


if __name__ == "__main__":
    main()
