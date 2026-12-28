#!/usr/bin/env python3
"""Exercise infra/zones.py against a local stand-in for the Cloudflare API.

The tool is run as a subprocess so the assertions cover the real CLI path:
argument parsing, exit codes, and the create/report/wait decisions.
"""
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "zones.py")


class FakeCloudflare:
    def __init__(self):
        self.zones = {}
        self.creates = 0
        self.rechecks = 0
        self.activates_after_checks = 1

    def create(self, name):
        self.creates += 1
        zone = {
            "id": f"zone{self.creates}",
            "name": name,
            "status": "pending",
            "name_servers": ["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"],
        }
        self.zones[name] = zone
        return zone


class Handler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, *args):
        pass

    def reply(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/accounts":
            return self.reply({"success": True, "result": [{"id": "acct1", "name": "Test"}]})
        if url.path == "/zones":
            name = (parse_qs(url.query).get("name") or [""])[0]
            found = [z for z in self.state.zones.values() if z["name"] == name]
            return self.reply({"success": True, "result": found})
        if url.path.startswith("/zones/"):
            zid = url.path.split("/")[2]
            for zone in self.state.zones.values():
                if zone["id"] == zid:
                    return self.reply({"success": True, "result": zone})
            return self.reply({"success": False, "errors": [{"code": 1001, "message": "no zone"}]}, 404)
        return self.reply({"success": False, "errors": [{"code": 1000, "message": "bad path"}]}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/zones":
            zone = self.state.create(body["name"])
            return self.reply({"success": True, "result": zone})
        if self.path.endswith("/activation_check"):
            zid = self.path.split("/")[2]
            self.state.rechecks += 1
            for zone in self.state.zones.values():
                if zone["id"] == zid and self.state.rechecks >= self.state.activates_after_checks:
                    zone["status"] = "active"
            return self.reply({"success": True, "result": {}})
        return self.reply({"success": False, "errors": [{"code": 1000, "message": "bad path"}]}, 404)


class ZoneToolTest(unittest.TestCase):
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

    def run_tool(self, *args, token="test-token"):
        env = dict(os.environ, TEST_CF_TOKEN=token)
        return subprocess.run(
            [sys.executable, TOOL, "--api-base", self.base, "--token-env", "TEST_CF_TOKEN", *args],
            capture_output=True, text=True, env=env, timeout=60,
        )

    def test_missing_token_is_reported(self):
        res = self.run_tool("--domain", "example.com", token="")
        self.assertEqual(res.returncode, 1)
        self.assertIn("is empty", res.stderr)

    def test_invalid_domain_is_rejected(self):
        before = self.state.creates
        res = self.run_tool("--domain", "not a domain")
        self.assertEqual(res.returncode, 1)
        self.assertIn("not a registrable domain", res.stderr)
        self.assertEqual(self.state.creates, before)

    def test_report_only_never_creates(self):
        before = self.state.creates
        res = self.run_tool("--domain", "report-only.test")
        self.assertEqual(res.returncode, 2)
        self.assertIn("absent", res.stdout)
        self.assertEqual(self.state.creates, before)

    def test_create_then_idempotent(self):
        first = self.run_tool("--domain", "created.test", "--create")
        self.assertEqual(first.returncode, 2, first.stdout + first.stderr)
        self.assertIn("ada.ns.cloudflare.com", first.stdout)
        self.assertIn("status:  pending", first.stdout)
        creates_after_first = self.state.creates

        second = self.run_tool("--domain", "created.test", "--create")
        self.assertEqual(second.returncode, 2)
        self.assertEqual(self.state.creates, creates_after_first,
                         "an existing zone must not be created twice")
        self.assertIn("created.test:", second.stdout)

    def test_recheck_activates_and_exits_zero(self):
        self.state.activates_after_checks = self.state.rechecks + 1
        res = self.run_tool("--domain", "activating.test", "--create", "--recheck")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("status:  active", res.stdout)

    def test_wait_reports_active(self):
        self.state.activates_after_checks = 0  # already satisfied on next check
        self.state.create("waiting.test")
        res = self.run_tool("--domain", "waiting.test", "--recheck", "--wait", "5")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("active", res.stdout)

    def test_json_report(self):
        self.state.create("json.test")
        res = self.run_tool("--domain", "json.test", "--json")
        payload = res.stdout[res.stdout.index("["):]
        report = json.loads(payload)
        self.assertEqual(report[0]["name"], "json.test")
        self.assertIn("name_servers", report[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
