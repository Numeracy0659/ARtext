#!/usr/bin/env python3
"""Minimal MCP-shaped server used to prove the whole chain end to end.

Serves /mcp (JSON-RPC: initialize, tools/list, tools/call, ping), /sse
(incremental text/event-stream, to verify streaming survives the proxy) and
/health. No scanning, no external calls.
"""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS = [
    {"name": "smoke_echo", "description": "echo back the arguments",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "smoke_whoami", "description": "report the fleet member name",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "smoke_stream", "description": "emit progress notifications, then a result",
     "inputSchema": {"type": "object", "properties": {
         "steps": {"type": "integer"}, "delay": {"type": "number"}}}},
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._json({"ok": True, "service": "smoke-mcp"})
        if self.path.startswith("/sse"):
            # chunked framing is required: a proxy in the path cannot delimit a
            # body that has neither Content-Length nor Transfer-Encoding, and
            # will buffer the whole stream before forwarding it.
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-cache")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            for i in range(8):
                payload = f"event: tick\ndata: {{\"n\":{i},\"t\":{time.time():.3f}}}\n\n".encode()
                self.wfile.write(f"{len(payload):X}\r\n".encode() + payload + b"\r\n")
                self.wfile.flush()
                time.sleep(1)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            self.close_connection = True
            return
        return self._json({"ok": False, "error": "not found"}, 404)

    def _start_stream(self):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()

    def _chunk(self, obj):
        payload = ("event: message\ndata: " + json.dumps(obj) + "\n\n").encode()
        self.wfile.write(f"{len(payload):X}\r\n".encode() + payload + b"\r\n")
        self.wfile.flush()

    def _stream_call(self, rid, steps, delay):
        """Streamable HTTP: the POST response itself is the event stream.

        Quick tunnels buffer GET streams as a demo guardrail, but they forward
        POST bodies and responses in real time, which is why MCP's current
        transport is POST-first.
        """
        self._start_stream()
        try:
            for i in range(steps):
                self._chunk({"jsonrpc": "2.0", "method": "notifications/progress",
                             "params": {"progressToken": rid, "progress": i + 1,
                                        "total": steps, "t": round(time.time(), 3)}})
                time.sleep(delay)
            self._chunk({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                {"type": "text", "text": json.dumps({"steps": steps, "delay": delay})}]}})
        finally:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            self.close_connection = True

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json({"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32700, "message": "parse error"}}, 400)

        method, rid = req.get("method"), req.get("id")
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "smoke-mcp", "version": "0.1.0"},
            }
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            if name == "smoke_echo":
                result = {"content": [{"type": "text",
                                       "text": json.dumps(params.get("arguments") or {})}]}
            elif name == "smoke_whoami":
                result = {"content": [{"type": "text", "text": "smoke-mcp in fleet"}]}
            elif name == "smoke_stream":
                a = params.get("arguments") or {}
                return self._stream_call(rid, int(a.get("steps", 6)), float(a.get("delay", 0.5)))
            else:
                return self._json({"jsonrpc": "2.0", "id": rid,
                                   "error": {"code": -32602, "message": "unknown tool"}}, 200)
        elif method == "ping":
            result = {}
        else:
            return self._json({"jsonrpc": "2.0", "id": rid,
                               "error": {"code": -32601, "message": "method not found"}}, 200)

        return self._json({"jsonrpc": "2.0", "id": rid, "result": result})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args()
    print(f"smoke-mcp listening on 127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
