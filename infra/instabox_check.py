#!/usr/bin/env python3
"""Measure what an edge does to a streaming MCP endpoint.

The InstaBox port mapping gives a stable public hostname per port, which is the
attraction: no tunnel, no zone, no rotating name. Whether it can carry MCP
depends on three things this measures rather than assumes -- does a GET stream
arrive incrementally, does a POST response stream, and does a WebSocket upgrade
survive. A buffered POST would rule the edge out no matter how stable the name is.

    infra/instabox_check.py --host 8082-abc.instabox.tech
    infra/instabox_check.py --host <alias> --key $MMCP_PROXY_KEY   # control run

The host must serve the fleet's /mcp and /sse, i.e. run fleet/run.sh behind it.
"""
from __future__ import annotations

import argparse
import json
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request

UA = "fleet-doctor/1.0 (+https://github.com/Numeracy0659/ARtext)"


def headers_for(key):
    h = {"User-Agent": UA}
    if key:
        h["X-Proxy-Key"] = key
    return h


def probe_headers(host, path="/", key=None):
    """TLS, HTTP version and the proxy's own headers, which identify the edge."""
    url = f"https://{host}{path}"
    req = urllib.request.Request(url, headers=headers_for(key))
    start = time.time()
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return {"status": r.status, "ms": round((time.time() - start) * 1000),
                    "http": r.headers.get("x-http-version") or r.version,
                    "server": r.headers.get("server"),
                    "headers": {k.lower(): v for k, v in r.headers.items()},
                    "ctype": r.headers.get("content-type")}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "ms": round((time.time() - start) * 1000),
                "server": e.headers.get("server"), "ctype": e.headers.get("content-type")}
    except Exception as e:
        return {"error": str(e)[:120]}


def stream_spread(host, key, method, path, body=None, timeout=40):
    """Timestamps of each event as it arrives; a burst means the edge buffered it."""
    h = headers_for(key)
    h["Accept"] = "text/event-stream"
    if body is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(f"https://{host}{path}",
                                 data=json.dumps(body).encode() if body else None,
                                 method=method, headers=h)
    start = time.time()
    stamps = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if "text/event-stream" not in (r.headers.get("content-type") or ""):
                return stamps, f"content-type {r.headers.get('content-type')}"
            for line in r:
                if line.startswith(b"event:"):
                    stamps.append(round(time.time() - start, 2))
    except Exception as e:
        return stamps, str(e)[:120]
    return stamps, ""


def verdict(stamps, err):
    if not stamps:
        return f"no events [{err}]" if err else "no events"
    spread = stamps[-1] - stamps[0]
    if spread > 0.5:
        return f"STREAMS (spread {spread:.2f}s)"
    return f"BUFFERED (spread {spread:.2f}s, all at {stamps[0]}s)"


def websocket_upgrade(host, key, path="/"):
    """A 101 means the edge forwards the upgrade; anything else means it does not."""
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=15) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as s:
                req = [f"GET {path} HTTP/1.1", f"Host: {host}",
                       "Upgrade: websocket", "Connection: Upgrade",
                       "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
                       "Sec-WebSocket-Version: 13", f"User-Agent: {UA}"]
                if key:
                    req.append(f"X-Proxy-Key: {key}")
                s.sendall(("\r\n".join(req) + "\r\n\r\n").encode())
                head = s.recv(2048).decode("latin-1", "replace")
                return head.split("\r\n")[0] if head else "no response"
    except Exception as e:
        return f"error {str(e)[:80]}"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True, help="hostname only, no scheme")
    ap.add_argument("--key", default=None, help="sent as X-Proxy-Key if the edge needs it")
    ap.add_argument("--base", default="", help="path prefix, e.g. /f/smoke when behind the alias")
    ap.add_argument("--steps", type=int, default=5)
    ap.add_argument("--delay", type=float, default=0.5)
    a = ap.parse_args()
    host = a.host.replace("https://", "").strip("/")
    base = "/" + a.base.strip("/") if a.base.strip("/") else ""

    head = probe_headers(host, f"{base}/health", a.key) or probe_headers(host, f"{base}/", a.key)
    print(f"edge   : {head.get('status')} in {head.get('ms')}ms  server={head.get('server')}")
    hdrs = head.get("headers") or {}
    for name in ("cf-ray", "x-served-by", "x-cache", "via", "content-type"):
        if name in hdrs:
            print(f"         {name}: {hdrs[name][:70]}")

    get_stamps, get_err = stream_spread(host, a.key, "GET", f"{base}/sse")
    print(f"GET-SSE: {verdict(get_stamps, get_err)}  {get_stamps}")

    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "smoke_stream",
                       "arguments": {"steps": a.steps, "delay": a.delay}}}
    post_stamps, post_err = stream_spread(host, a.key, "POST", f"{base}/mcp", body)
    print(f"POST   : {verdict(post_stamps, post_err)}  {post_stamps}")

    ws = websocket_upgrade(host, a.key, base or "/")
    print(f"WS     : {ws}")

    usable = len(post_stamps) > 1 and (post_stamps[-1] - post_stamps[0]) > 0.5
    print("\nverdict:", "usable for MCP -- POST responses stream" if usable
          else "NOT usable for MCP -- POST responses arrive buffered")
    return 0 if usable else 1


if __name__ == "__main__":
    sys.exit(main())
