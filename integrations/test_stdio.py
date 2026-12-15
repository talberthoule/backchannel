"""Real SDK subprocess against a private fake with no credentials or app data."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import sys
import unittest
from uuid import uuid4

from mcp import Client, StdioServerParameters

KEY = f"bc1.{uuid4()}.{'x' * 43}"
BASE = "/api/integrations/v1/sessions"


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.requests.append((self.path, self.headers))
        if self.path == "/api/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("X-Backchannel-Instance", "never-send")
        elif self.server.redirect:
            self.send_response(302)
            self.send_header("Location", "/unexpected")
            body = b""
        else:
            self.send_response(200)
            body = b'{"version":1,"items":[]}'
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def adapter(root, **config):
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).with_name("backchannel_mcp.py"))],
        env=dict(BACKCHANNEL_DATA_DIR=root, BACKCHANNEL_TOKEN=KEY, **config),
    )
    return Client(params)


class StdioContract(unittest.IsolatedAsyncioTestCase):
    async def test_all_reads_and_reveal_headers(self):
        root = self.enterContext(TemporaryDirectory())
        http = self.enterContext(HTTPServer(("127.0.0.1", 0), Fake))
        http.redirect = False
        http.requests = []
        Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.shutdown)
        lock = Path(root) / "launcher.json"
        sid = str(uuid4())
        async with adapter(root, BACKCHANNEL_ON_DEVICE="1") as client:
            self.assertEqual({t.name for t in (await client.list_tools()).tools}, {"list_sessions", "read_session"})
            offline = await client.call_tool("list_sessions", {})
            self.assertIn("unavailable", offline.structured_content["error"])
            lock.write_text(json.dumps({"port": http.server_port, "token": "other-instance"}))
            refused = await client.call_tool("list_sessions", {})
            self.assertIn("verify", refused.structured_content["error"])
            self.assertEqual(len(http.requests), 1)
            path, health = http.requests.pop()
            self.assertEqual(path, "/api/health")
            self.assertNotIn("Authorization", health)
            lock.write_text(json.dumps({"port": http.server_port, "token": "never-send"}))
            for reveal in (False, True):
                for name in ("sessions", "session", "transcript", "insights", "speakers",
                             "documents", "directives", "signals", "usage", "briefings"):
                    with self.subTest(name=name, reveal=reveal):
                        if name == "sessions":
                            result = await client.call_tool("list_sessions", {"search": "A/B", "reveal": reveal})
                            path = BASE
                        else:
                            result = await client.call_tool("read_session", {
                                "session_id": sid, "resource": name, "reveal": reveal,
                            })
                            path = f"{BASE}/{sid}" + ("" if name == "session" else "/" + name)
                        self.assertEqual(result.structured_content, {"version": 1, "items": []})
                        url, headers = http.requests.pop()
                        check, health = http.requests.pop()
                        self.assertEqual(check, "/api/health")
                        self.assertNotIn("Authorization", health)
                        self.assertNotIn("X-Backchannel-Instance", health)
                        self.assertNotIn("X-Backchannel-Instance", headers)
                        self.assertEqual(url, path + "?limit=25&offset=0")
                        self.assertEqual(headers["Authorization"], "Bearer " + KEY)
                        self.assertEqual(headers.get("X-Backchannel-Reveal"), "on-device" if reveal else None)
                        self.assertEqual(headers.get("X-Backchannel-Search"), "A%2FB" if name == "sessions" else None)
            http.redirect = True
            denied = await client.call_tool("list_sessions", {})
            self.assertIn("302", denied.structured_content["error"])
            http.requests.pop(0)
            self.assertEqual(len(http.requests), 1)
        async with adapter(root, BACKCHANNEL_PORT=str(http.server_port)) as client:
            blocked = await client.call_tool("list_sessions", {"reveal": True})
            self.assertIn("disabled", blocked.structured_content["error"])
            self.assertEqual(len(http.requests), 1)
