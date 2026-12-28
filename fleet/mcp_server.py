#!/usr/bin/env python3
"""A spec-shaped MCP server over Streamable HTTP, stdlib only.

Real clients do not start with tools/list: they send `initialize`, expect an
`Mcp-Session-Id` back, then `notifications/initialized`, then their calls with
that id attached. A toy server that only answers tools/list fails every real
client, so this one implements the handshake, session lifetime, GET/DELETE and
both response shapes (JSON, or an event stream when the client asks for one).

    python3 fleet/mcp_server.py --port 8100

Tools: echo, whoami, progress (streams), long_task (bounded sleep).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = "2025-06-18"
SUPPORTED = {"2024-11-05", "2025-03-26", "2025-06-18"}
SESSIONS: dict[str, dict] = {}
LOCK = threading.Lock()
SESSION_TTL = 1800      # idle seconds before a session is dropped
SESSION_MAX = 512       # hard cap so a hostile client cannot grow the dict freely

TOOLS = [
    {"name": "echo", "description": "echo back the arguments",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "whoami", "description": "identify this fleet member",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "progress", "description": "emit progress notifications, then a result",
     "inputSchema": {"type": "object", "properties": {
         "steps": {"type": "integer"}, "delay": {"type": "number"}}}},
    {"name": "long_task", "description": "sleep for a bounded number of seconds",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}}},
]


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", file=sys.stderr, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fleet-mcp/1.0"

    # ---- plumbing -------------------------------------------------------
    def _json(self, obj, status=200, extra=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _err(self, rid, code, message, status=200):
        self._json({"jsonrpc": "2.0", "id": rid,
                    "error": {"code": code, "message": message}}, status)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, authorization, mcp-session-id, x-proxy-key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Expose-Headers", "mcp-session-id")

    def log_message(self, *a):
        pass

    # ---- handshake ------------------------------------------------------
    def _session(self):
        sid = self.headers.get("mcp-session-id")
        if not sid:
            return None
        with LOCK:
            sess = SESSIONS.get(sid)
            if sess and time.time() - sess["seen"] <= SESSION_TTL:
                sess["seen"] = time.time()
                return sess
            SESSIONS.pop(sid, None)
            return None

    def _stream(self, rid, steps, delay):
        """The POST response itself is the event stream, which is what a quick
        tunnel forwards in real time (it holds GET streams back)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self._cors()
        self.end_headers()
        try:
            for i in range(steps):
                payload = ("event: message\ndata: " + json.dumps({
                    "jsonrpc": "2.0", "method": "notifications/progress",
                    "params": {"progressToken": rid, "progress": i + 1,
                               "total": steps, "t": round(time.time(), 3)}}) + "\n\n").encode()
                self.wfile.write(f"{len(payload):X}\r\n".encode() + payload + b"\r\n")
                self.wfile.flush()
                time.sleep(delay)
            final = ("event: message\ndata: " + json.dumps({
                "jsonrpc": "2.0", "id": rid, "result": {"content": [
                    {"type": "text", "text": json.dumps({"steps": steps, "delay": delay})}]}}) + "\n\n").encode()
            self.wfile.write(f"{len(final):X}\r\n".encode() + final + b"\r\n")
        finally:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            self.close_connection = True

    # ---- routes ---------------------------------------------------------
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        sid = self.headers.get("mcp-session-id")
        with LOCK:
            SESSIONS.pop(sid, None)
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.rstrip("/") == "/health":
            return self._json({"ok": True, "member": socket.gethostname(),
                               "sessions": len(SESSIONS)})
        # No server-initiated stream; the spec allows 405 here.
        if self.path.rstrip("/") in ("/mcp", "/sse"):
            return self._json({"ok": False, "error": "use POST /mcp"}, 405)
        return self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            msg = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._json({"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32700, "message": "parse error"}}, 400)
        if isinstance(msg, list):
            return self._err(None, -32600, "batch requests are not supported")

        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if self.path.rstrip("/") not in ("/mcp", "/"):
            return self._json({"ok": False, "error": "not found"}, 404)

        if method == "initialize":
            sid = secrets.token_urlsafe(18)
            wanted = params.get("protocolVersion")
            version = wanted if wanted in SUPPORTED else PROTOCOL
            now = time.time()
            with LOCK:
                for stale in [k for k, v in SESSIONS.items() if now - v["seen"] > SESSION_TTL]:
                    SESSIONS.pop(stale, None)
                if len(SESSIONS) >= SESSION_MAX:
                    SESSIONS.pop(min(SESSIONS, key=lambda k: SESSIONS[k]["seen"]), None)
                SESSIONS[sid] = {"version": version, "client": params.get("clientInfo"), "seen": now}
            log(f"initialize from {params.get('clientInfo')} -> {sid[:8]}… ({version})")
            return self._json({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "fleet-mcp", "version": "1.0.0"}}},
                extra={"Mcp-Session-Id": sid})

        # Everything after initialize needs the session the client was given.
        session = self._session()
        if session is None:
            return self._err(rid, -32600, "missing or unknown Mcp-Session-Id", 400)

        if method == "notifications/initialized":
            self.send_response(202)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if method == "ping":
            return self._json({"jsonrpc": "2.0", "id": rid, "result": {}}, extra={"Mcp-Session-Id": self.headers.get("mcp-session-id")})

        if method == "tools/list":
            return self._json({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}},
                              extra={"Mcp-Session-Id": self.headers.get("mcp-session-id")})

        if method == "tools/call":
            name = params.get("name")
            a = params.get("arguments") or {}
            if name == "echo":
                return self._json({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                    {"type": "text", "text": json.dumps(a)}]}},
                    extra={"Mcp-Session-Id": self.headers.get("mcp-session-id")})
            if name == "whoami":
                return self._json({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                    {"type": "text", "text": json.dumps({"member": socket.gethostname(),
                                                         "session": session["version"]})}]}},
                    extra={"Mcp-Session-Id": self.headers.get("mcp-session-id")})
            if name == "progress":
                accept = (self.headers.get("Accept") or "").lower()
                if "text/event-stream" in accept:
                    return self._stream(rid, int(a.get("steps", 5)), float(a.get("delay", 0.4)))
                return self._json({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                    {"type": "text", "text": json.dumps({"steps": a.get("steps", 5)})}]}},
                    extra={"Mcp-Session-Id": self.headers.get("mcp-session-id")})
            if name == "long_task":
                time.sleep(max(0.0, min(600.0, float(a.get("seconds", 1)))))
                return self._json({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                    {"type": "text", "text": "done"}]}},
                    extra={"Mcp-Session-Id": self.headers.get("mcp-session-id")})
            return self._err(rid, -32602, f"unknown tool {name}")

        return self._err(rid, -32601, f"method not found: {method}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8100)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(json.dumps({"ok": True, "listening": f"{a.host}:{a.port}"}), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
