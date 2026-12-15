import re
import unittest
from pathlib import Path


class FrontendNginxConfigTests(unittest.TestCase):
    def test_default_publications_are_loopback_only(self):
        compose = Path(__file__).resolve().parents[2] / "docker-compose.yml"
        if not compose.is_file():
            self.skipTest("Compose file unavailable in this backend-only environment")
        bindings = re.findall(r'^ +- "([^"]+:\d+:\d+)"', compose.read_text(encoding="utf8"), re.M)
        self.assertCountEqual(bindings, [
            "127.0.0.1:5432:5432", "127.0.0.1:8001:8000",
            "${BACKCHANNEL_FRONTEND_BIND:-127.0.0.1}:3000:8080",
        ])

    def test_compose_runtime_and_base_image_pins(self):
        root = Path(__file__).resolve().parents[2]
        if not (root / "docker-compose.yml").is_file():
            self.skipTest("Compose file unavailable in this backend-only environment")
        compose = (root / "docker-compose.yml").read_text(encoding="utf8")
        images = re.findall(r"^ +image: (\S+)", compose, re.M)
        for service, uid in (("backend", "10001:10001"), ("frontend", "101:101")):
            dockerfile = (root / service / "Dockerfile").read_text(encoding="utf8")
            images.extend(re.findall(r"^FROM (\S+)", dockerfile, re.M))
            self.assertEqual(re.findall(r"^USER (.+)$", dockerfile, re.M)[-1], uid)
            block = compose.split(f"\n  {service}:\n")[1].split("\n\n")[0]
            self.assertIn("cap_drop: [ALL]", block)
            self.assertIn("no-new-privileges:true", block)
            self.assertNotIn("user:", block)
        self.assertGreaterEqual(len(images), 5)
        for image in images:
            self.assertRegex(image, r"@sha256:[a-f0-9]{64}$")
        init = compose.split("\n  data-init:\n")[1].split("\n\n")[0]
        self.assertIn("network_mode: none", init)
        self.assertIn("read_only: true", init)
        self.assertNotIn("env_file", init)
        self.assertIn("condition: service_completed_successfully", compose)
        self.assertIn("./backend/app:/app/app:ro", compose)

    def test_api_proxy_allows_long_audio_imports(self):
        config_path = Path(__file__).resolve().parents[2] / "frontend" / "nginx.conf"
        if not config_path.is_file():
            self.skipTest("frontend/nginx.conf is unavailable in this backend-only environment")
        config = config_path.read_text(encoding="utf-8")
        api_block_match = re.search(r"location /api/ \{(?P<body>.*?)\n    \}", config, flags=re.DOTALL)

        self.assertIn("gzip on;", config)
        self.assertIn('add_header Cache-Control $asset_cache;', config)
        self.assertIn('    /index.html "no-cache";', config)
        self.assertIn("proxy_http_version 1.1;", api_block_match.group("body"))
        self.assertIn("location ^~ /api/integrations {", config)
        self.assertIn("map $http_upgrade $connection_upgrade", config)
        self.assertIn("proxy_set_header Connection $connection_upgrade;", config)
        self.assertIsNotNone(api_block_match)
        api_block = api_block_match.group("body")
        self.assertIn("proxy_read_timeout 1800s;", api_block)
        self.assertIn("proxy_send_timeout 1800s;", api_block)


if __name__ == "__main__":
    unittest.main()
