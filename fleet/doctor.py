#!/usr/bin/env python3
"""Probe every fleet member through the Worker and report what actually answers."""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

import yaml

# trycloudflare sits behind Cloudflare's bot protection: the default
# Python-urllib signature is rejected with error 1010, so identify honestly.
UA = "fleet-doctor/1.0 (+https://github.com/Numeracy0659/ARtext)"


def rpc(worker, key, name, method, timeout=20):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method}).encode()
    req = urllib.request.Request(
        f"{worker}/f/{name}/mcp", data=body, method="POST",
        headers={"X-Proxy-Key": key, "Content-Type": "application/json",
                 "User-Agent": UA, "Accept": "application/json, text/event-stream"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode()[:400]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]
    except Exception as e:
        return 0, str(e)


def post_sse_check(worker, key, name, steps=5, delay=0.5, timeout=30):
    """Streamable HTTP: the POST response is the event stream.

    Quick tunnels buffer GET streams by design, so this is the transport that
    can actually deliver progress in real time through one.
    """
    body = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                       "params": {"name": "smoke_stream",
                                  "arguments": {"steps": steps, "delay": delay}}}).encode()
    req = urllib.request.Request(
        f"{worker}/f/{name}/mcp", data=body, method="POST",
        headers={"X-Proxy-Key": key, "Content-Type": "application/json",
                 "User-Agent": UA, "Accept": "text/event-stream"})
    start = time.time()
    stamps = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if "text/event-stream" not in (r.headers.get("content-type") or ""):
                return stamps, f"unexpected content-type {r.headers.get('content-type')}"
            for line in r:
                if line.startswith(b"data:"):
                    stamps.append(round(time.time() - start, 2))
    except Exception as e:
        return stamps, str(e)[:80]
    return stamps, ""


def sse_check(worker, key, name, timeout=12):
    """Legacy GET stream. Expected to arrive in one burst on a quick tunnel."""
    req = urllib.request.Request(f"{worker}/f/{name}/sse",
                                 headers={"X-Proxy-Key": key, "User-Agent": UA,
                                          "Accept": "text/event-stream"})
    start = time.time()
    stamps = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            while time.time() - start < timeout:
                line = r.readline()
                if not line:
                    break
                if line.startswith(b"event:"):
                    stamps.append(round(time.time() - start, 2))
                if len(stamps) >= 4:
                    break
    except Exception:
        pass
    return stamps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--manifest", default="fleet/servers.yaml")
    ap.add_argument("--only", default="")
    args = ap.parse_args()

    manifest = yaml.safe_load(open(args.manifest))
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    names = [s["name"] for s in manifest.get("servers", []) if s.get("enabled", True)]
    if only:
        names = [n for n in names if n in only]

    # Third-party servers require the handshake before tools/list, so drive each
    # member through the real client path instead of a bare JSON-RPC call.
    print(f"{'member':<14} {'status':<8} result")
    bad = 0
    for name in names:
        out = subprocess.run(
            [sys.executable, "fleet/client_check.py",
             "--url", f"{args.worker}/f/{name}/mcp",
             "--header", f"X-Proxy-Key: {args.key}"],
            capture_output=True, text=True, timeout=120)
        lines = [l for l in out.stdout.splitlines() if l.startswith("tools/list")]
        summary = (lines[0].split(":", 1)[1].strip() if lines else
                   (out.stderr or out.stdout).strip().splitlines()[-1][:120] if (out.stderr or out.stdout).strip() else "no output")
        status = "ok" if out.returncode == 0 else "FAIL"
        bad += out.returncode != 0
        print(f"{name:<14} {status:<8} {summary}")
    if bad:
        print(f"\n{bad} member(s) failed the handshake", flush=True)

    if names:
        stamps, err = post_sse_check(args.worker, args.key, names[0])
        spread = (stamps[-1] - stamps[0]) if len(stamps) > 1 else 0
        verdict = "STREAMING" if spread > 0.5 else ("no events" if not stamps else "BUFFERED")
        print(f"\nPOST-SSE via {names[0]} (streamable HTTP): {len(stamps)} events at {stamps}"
              f" -> spread {spread}s -> {verdict}{(' [' + err + ']') if err else ''}")

        stamps = sse_check(args.worker, args.key, names[0])
        spread = (stamps[-1] - stamps[0]) if len(stamps) > 1 else 0
        verdict = "STREAMING" if spread > 0.5 else "BUFFERED or unavailable"
        print(f"GET-SSE  via {names[0]} (legacy transport): events at {stamps}"
              f" -> spread {spread}s -> {verdict}")


if __name__ == "__main__":
    main()
