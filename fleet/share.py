#!/usr/bin/env python3
"""Serve one file at an unguessable path for a limited number of fetches.

    fleet/share.py --file endpoints/endpoints.md --port 12000 --uses 2

Prints the path to hand out. GETs with the right token are counted; HEAD is not.
The process exits once the allowance is spent, so the file stops being reachable
without anyone having to remember to take it down.
"""
from __future__ import annotations

import argparse
import http.server
import pathlib
import secrets
import socketserver
import sys
import threading


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--port", type=int, default=12000)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--uses", type=int, default=1)
    ap.add_argument("--token", default=None)
    args = ap.parse_args()

    path = pathlib.Path(args.file).resolve()
    body = path.read_bytes()
    name = path.name
    token = args.token or secrets.token_urlsafe(12)
    route = f"/{token}/{name}"
    remaining = {"n": args.uses}
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            sys.stderr.write("share: " + (fmt % a) + "\n")

        def _send(self, head_only: bool) -> None:
            if self.path.split("?")[0] != route:
                self.send_response(404)
                self.end_headers()
                return
            with lock:
                if remaining["n"] <= 0:
                    self.send_response(410)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"link expired\n")
                    return
                if not head_only:
                    remaining["n"] -= 1
                left = remaining["n"]
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
            if left <= 0:
                threading.Thread(target=self.server.shutdown, daemon=True).start()

        def do_HEAD(self):
            self._send(True)

        def do_GET(self):
            self._send(False)

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with Server((args.bind, args.port), Handler) as httpd:
        print(f"{route}", flush=True)
        sys.stderr.write(f"share: {path.name} ({len(body)} bytes), {args.uses} fetch(es)\n")
        httpd.serve_forever()
    sys.stderr.write("share: allowance spent, exiting\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
