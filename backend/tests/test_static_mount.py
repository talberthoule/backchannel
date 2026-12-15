import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient


class MountFrontendTests(unittest.TestCase):
    def test_noop_when_dist_unset(self):
        from app.main import mount_frontend

        app = FastAPI()
        before = len(app.routes)
        mount_frontend(app, "")
        self.assertEqual(len(app.routes), before)

    def test_mounts_static_files_when_dist_set(self):
        from app.main import mount_frontend

        app = FastAPI()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "index.html").write_text("<html></html>")
            mount_frontend(app, tmp)
            response = TestClient(app).get("/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["x-frame-options"], "DENY")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            policy = response.headers["content-security-policy"]
            self.assertIn("script-src 'self';", policy)
            self.assertIn("img-src 'self' data:;", policy)
            nginx = Path(__file__).resolve().parents[2] / "frontend" / "nginx.conf"
            if nginx.exists():
                self.assertIn(f'add_header Content-Security-Policy "{policy}" always;', nginx.read_text())
            self.assertTrue(
                any(getattr(r, "name", "") == "frontend" for r in app.routes)
            )


if __name__ == "__main__":
    unittest.main()
