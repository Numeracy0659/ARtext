#!/usr/bin/env python3
"""Exercise infra/tunnel.py against a local stand-in for the Cloudflare API.

Run as a subprocess so the assertions cover the real CLI path: report-only
behaviour, the create sequence, and idempotency on a second run.
"""
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "tunnel.py")


class FakeCloudflare:
    def __init__(self):
        self.zones = {}
        self.tunnels = {}
        self.configs = {}
        self.dns = {}
        self.counts = {"zone": 0, "tunnel": 0, "dns": 0, "config": 0}

    def add_zone(self, name, status="active"):
        zid = f"zone{len(self.zones) + 1}"
        self.zones[name] = {"id": zid, "name": name, "status": status,
                            "name_servers": ["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"]}
        return self.zones[name]


class Handler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, *a):
        pass

    def reply(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def ok(self, result):
        return self.reply({"success": True, "result": result})

    def do_GET(self):
        u = urlparse(self.path)
        s = self.state
        if u.path == "/accounts":
            return self.ok([{"id": "acct1", "name": "Test"}])
        if u.path == "/zones":
            name = (parse_qs(u.query).get("name") or [""])[0]
            return self.ok([z for z in s.zones.values() if z["name"] == name])
        m = re.fullmatch(r"/accounts/[^/]+/cfd_tunnel", u.path)
        if m:
            name = (parse_qs(u.query).get("name") or [""])[0]
            return self.ok([t for t in s.tunnels.values() if t["name"] == name])
        m = re.fullmatch(r"/accounts/[^/]+/cfd_tunnel/([^/]+)/token", u.path)
        if m:
            return self.ok("tok-" + m.group(1))
        m = re.fullmatch(r"/accounts/[^/]+/cfd_tunnel/([^/]+)/configurations", u.path)
        if m:
            return self.ok({"config": {"ingress": s.configs.get(m.group(1), [])}})
        m = re.fullmatch(r"/zones/([^/]+)/dns_records", u.path)
        if m:
            name = (parse_qs(u.query).get("name") or [""])[0]
            return self.ok([r for r in s.dns.values() if r["name"] == name])
        return self.reply({"success": False, "errors": [{"code": 1000, "message": "bad path " + u.path}]}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        u = urlparse(self.path)
        s = self.state
        if u.path == "/zones":
            s.counts["zone"] += 1
            return self.ok(s.add_zone(body["name"], status="pending"))
        if re.fullmatch(r"/accounts/[^/]+/cfd_tunnel", u.path):
            s.counts["tunnel"] += 1
            tid = f"tun{s.counts['tunnel']}"
            s.tunnels[tid] = {"id": tid, "name": body["name"], "status": "inactive"}
            return self.ok(s.tunnels[tid])
        m = re.fullmatch(r"/zones/([^/]+)/dns_records", u.path)
        if m:
            s.counts["dns"] += 1
            rec = {"id": f"rec{s.counts['dns']}", "name": body["name"],
                   "type": body["type"], "content": body["content"], "proxied": body.get("proxied")}
            s.dns[rec["id"]] = rec
            return self.ok(rec)
        return self.reply({"success": False, "errors": [{"code": 1000, "message": "bad path"}]}, 404)

    def do_PUT(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        m = re.fullmatch(r"/accounts/[^/]+/cfd_tunnel/([^/]+)/configurations", urlparse(self.path).path)
        if m:
            self.state.counts["config"] += 1
            self.state.configs[m.group(1)] = body["config"]["ingress"]
            return self.ok({"config": body["config"]})
        return self.reply({"success": False, "errors": [{"code": 1000, "message": "bad path"}]}, 404)


class TunnelToolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = FakeCloudflare()
        Handler.state = cls.state
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def run_tool(self, *args, token="t0ken"):
        env = dict(os.environ, TEST_CF_TOKEN=token)
        return subprocess.run(
            [sys.executable, TOOL, "--api-base", self.base, "--token-env", "TEST_CF_TOKEN", *args],
            capture_output=True, text=True, env=env, timeout=60)

    def test_missing_token(self):
        res = self.run_tool("--zone", "delegated.test", token="")
        self.assertEqual(res.returncode, 1)
        self.assertIn("is empty", res.stderr)

    def test_hostname_outside_zone(self):
        res = self.run_tool("--zone", "delegated.test", "--hostname", "fleet.elsewhere.test")
        self.assertEqual(res.returncode, 1)
        self.assertIn("is not inside", res.stderr)

    def test_report_only_writes_nothing(self):
        self.state.add_zone("readonly.test")
        before = dict(self.state.counts)
        res = self.run_tool("--zone", "readonly.test")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("report only", res.stdout)
        self.assertEqual(self.state.counts, before)

    def test_apply_creates_everything_then_is_idempotent(self):
        self.state.add_zone("apply.test")
        args = ("--zone", "apply.test", "--hostname", "fleet.apply.test",
                "--service", "http://localhost:8080", "--apply")
        first = self.run_tool(*args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("CNAME -> tun1.cfargotunnel.com", first.stdout)
        self.assertIn("cloudflared tunnel run --token tok-tun1", first.stdout)
        counts = dict(self.state.counts)

        second = self.run_tool(*args)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("already routes", second.stdout)
        self.assertIn("already CNAME", second.stdout)
        self.assertEqual(self.state.counts["tunnel"], counts["tunnel"])
        self.assertEqual(self.state.counts["dns"], counts["dns"])
        self.assertEqual(self.state.counts["config"], counts["config"])

    def test_ingress_has_catch_all(self):
        self.state.add_zone("catchall.test")
        self.run_tool("--zone", "catchall.test", "--hostname", "fleet.catchall.test", "--apply")
        rules = list(self.state.configs.values())[-1]
        self.assertEqual(rules[-1], {"service": "http_status:404"})

    def test_pending_zone_prints_delegation(self):
        self.state.add_zone("pending.test", status="pending")
        res = self.run_tool("--zone", "pending.test")
        self.assertIn("ada.ns.cloudflare.com", res.stdout)
        self.assertIn("Nothing resolves until then", res.stdout)

    def test_absent_zone_needs_apply(self):
        res = self.run_tool("--zone", "absent.test")
        self.assertEqual(res.returncode, 1)
        self.assertIn("zone absent", res.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
