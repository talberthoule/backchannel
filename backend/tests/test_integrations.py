"""Public contract tests against real SQL queries over fictional rows."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session as Store
from sqlalchemy.pool import StaticPool

from app.database import get_db
from app.models import (
    Base, Directive, Document, PiiRevealEvent, Question, Session, SessionSynthesis,
    Speaker, TokenUsage, TranscriptEntry,
)
from app.routers import integrations
from app.services import integration_grants as grants
from app.services.redaction import redact_text
from app.services.pii.reveal_middleware import PiiRevealMiddleware

BASE = "/api/integrations/v1/sessions"
TOKEN = "[PERSON_1]"
REVEAL = {"X-Backchannel-Reveal": "on-device"}


class TestDatabase:
    """Adapt synchronous in-memory SQLite to the three async SQL operations."""
    __test__ = False

    def __init__(self, store):
        self.add = store.add
        self.commit = AsyncMock(side_effect=store.commit)
        self.rollback = AsyncMock(side_effect=store.rollback)
        self.execute = AsyncMock(side_effect=store.execute)
        self.scalar = AsyncMock(side_effect=store.scalar)


class GrantDelivery(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, DATA_DIR=temp))
        self.output = Path(temp) / "client.key"
        self.stdout, self.stderr = StringIO(), StringIO()
        self.enterContext(redirect_stdout(self.stdout))
        self.enterContext(redirect_stderr(self.stderr))
        self.enterContext(patch.object(grants.sys, "argv", [
            "grant-tool", "grant", "notebook", "--session", str(uuid4()), "--output", str(self.output),
        ]))

    def test_exclusive_token_delivery_never_prints_a_secret(self):
        grants.main()
        token = self.output.read_text().strip()
        self.assertEqual(grants.authenticate(token).label, "notebook")
        if os.name != "nt":
            self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(SystemExit):
            grants.main()
        self.assertEqual(self.output.read_text().strip(), token)
        self.assertEqual(len(list(grants.directory().glob("*.json"))), 1)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertNotIn(token, self.stderr.getvalue())

    def test_standalone_command_works_without_importing_backend_dependencies(self):
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "-S", grants.__file__, *sys.argv[1:]],
            check=True, capture_output=True,
        )
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"bc1.", result.stderr)
        self.assertEqual(grants.authenticate(self.output.read_text().strip()).label, "notebook")

    def test_docker_transfers_only_the_verifier(self):
        import json

        grants.sys.argv.append("--docker")
        with patch.object(grants.subprocess, "run") as send:
            grants.main()
        token = self.output.read_text().strip()
        self.assertNotIn(token.split(".")[-1], repr(send.call_args))
        self.assertIn("register", send.call_args.args[0])
        record = json.loads(send.call_args.kwargs["input"])
        self.assertFalse(grants.authenticate(token))
        grants._register(record)
        self.assertEqual(grants.authenticate(token).session, UUID(record["session"]))
        with self.assertRaises(FileExistsError):
            grants._register(record)
        with self.assertRaises(ValueError):
            grants._register(dict(record, id="../outside"))

    def test_registration_failure_removes_undelivered_token(self):
        original = grants._write_new

        def disk_full(path, payload):
            if path != self.output:
                raise OSError("storage unavailable")
            original(path, payload)

        with patch.object(grants, "_write_new", disk_full), self.assertRaises(SystemExit):
            grants.main()
        self.assertFalse(self.output.exists())
        self.assertFalse(list(grants.directory().glob("*.json")))
        self.assertNotIn("bc1.", self.stdout.getvalue() + self.stderr.getvalue())


class LocalReads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, DATA_DIR=temp.name, BACKCHANNEL_INTEGRATION_BRIDGE="0"))
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.store = self.enterContext(Store(engine))
        self.db = TestDatabase(self.store)
        self.sid, self.other, speaker = uuid4(), uuid4(), uuid4()
        sid = self.sid
        self.store.add_all([
            Session(id=sid, name=f"R&D 20% {TOKEN}", notes="EXCLUDED"),
            Session(id=self.other, name=f"Separate {TOKEN}"),
            Speaker(id=speaker, session_id=sid, name=TOKEN, display_name="EXCLUDED"),
            TranscriptEntry(session_id=sid, sequence=1, text=TOKEN, speaker_id=speaker, raw_text="EXCLUDED"),
            TranscriptEntry(session_id=sid, sequence=2, text="Next"),
            TranscriptEntry(session_id=self.other, sequence=0, text="EXCLUDED", speaker_id=speaker),
            Question(session_id=sid, question=TOKEN, lens_label="risk", starred=True),
            Directive(session_id=sid, text=TOKEN),
            Document(session_id=sid, filename="EXCLUDED", gemini_file_uri="EXCLUDED",
                     mime_type="text/plain", summary=TOKEN),
            TokenUsage(session_id=sid, source=TOKEN, model_id="test", cached_input_tokens=3),
            SessionSynthesis(session_id=sid, status="completed", mode="post_call", error_message="EXCLUDED",
                             strategic_signals=[{"title": TOKEN}], top_outcomes=[{"text": TOKEN}]),
        ])
        self.store.commit()

        async def mapping(db, key):
            return {TOKEN: "Aria" if key == sid else "Theo"}

        self.mapping = self.enterContext(patch.object(integrations.vault, "reveal_map", side_effect=mapping))
        app = FastAPI()
        app.add_middleware(PiiRevealMiddleware)
        app.include_router(integrations.router)
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8100))
        self.addCleanup(self.client.close)
        self.secret = grants.create("unit", sid, True)
        self.client.headers["Authorization"] = "Bearer " + self.secret
        self.detail = f"{BASE}/{sid}"

    def events(self):
        return self.store.scalars(select(PiiRevealEvent).order_by(PiiRevealEvent.at)).all()

    def test_stored_and_revealed_for_every_path(self):
        paths = {"sessions": BASE, "session": self.detail}
        for key in ("insights", "transcript", "speakers", "documents", "directives", "signals", "usage", "briefings"):
            paths[key] = f"{self.detail}/{key}"
        for reveal in (False, True):
            for name, path in paths.items():
                with self.subTest(name=name, reveal=reveal):
                    response = self.client.get(path, headers=REVEAL if reveal else {})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    page = response.json()
                    self.assertEqual(set(page), {"version", "items", "mode", "resource", "next_offset"})
                    self.assertEqual((page["version"], page["resource"]), (1, name))
                    self.assertEqual(page["mode"], "revealed" if reveal else "stored")
                    self.assertIn("Aria" if reveal else TOKEN, response.text)
                    self.assertNotIn(TOKEN if reveal else "Aria", response.text)
                    self.assertNotIn("EXCLUDED", response.text)
                    self.assertNotIn("Separate", response.text)
                    first = page["items"][0]
                    if name == "speakers":
                        self.assertEqual(first["transcript_entries"], 1)
                    if name == "insights":
                        self.assertEqual([first[k] for k in ("item_type", "lens_label", "starred")],
                                         ["question", "risk", True])
            if not reveal:
                self.mapping.assert_not_awaited()
                self.assertEqual(self.events(), [])
        events = self.events()
        self.assertEqual(len(events), len(paths))
        for event in events:
            self.assertEqual(event.session_id, self.sid)
            self.assertEqual(event.token_count, 1)
            self.assertIn(event.route, [f"integration/v1/{self.secret.split('.')[1]}/{k}" for k in paths])

    def test_search_paging_and_cross_session_isolation(self):
        self.client.headers["Authorization"] = "Bearer " + grants.create("all", None, True)
        both = self.client.get(BASE, headers=REVEAL).json()
        self.assertEqual({row["name"] for row in both["items"]}, {"R&D 20% Aria", "Separate Theo"})
        self.assertEqual({event.session_id for event in self.events()}, {self.sid, self.other})
        one = self.client.get(BASE, headers={"X-Backchannel-Search": "%25"}).json()
        self.assertEqual([row["id"] for row in one["items"]], [str(self.sid)])
        hidden = self.client.get(BASE, headers={**REVEAL, "X-Backchannel-Search": "Aria"}).json()
        self.assertEqual(hidden["items"], [])
        path = self.detail + "/transcript"
        self.assertEqual(self.client.get(path + "?limit=1").json()["next_offset"], 1)
        last = self.client.get(path + "?offset=1", headers=REVEAL).json()
        self.assertEqual(last["items"][0]["text"], "Next")
        self.assertIsNone(last["next_offset"])
        self.assertEqual(self.events()[-1].token_count, 0)
        self.assertEqual(self.client.get(path + "?limit=101").status_code, 422)

    def test_no_reveal_or_read_without_authority(self):
        for header in ({"Origin": "http://localhost"}, {"Host": "192.168.0.2"},
                       {"X-Real-IP": "127.0.0.1"}, {"X-Backchannel-Reveal": "true"}):
            self.assertEqual(self.client.get(BASE, headers=header).status_code, 403)
        limited = grants.create("stored", self.sid, False)
        self.client.headers["Authorization"] = "Bearer " + limited
        self.assertEqual(self.client.get(BASE, headers=REVEAL).status_code, 403)
        self.assertEqual(self.client.get(BASE + "?reveal=1").json()["mode"], "stored")
        self.assertEqual(self.client.get(f"{BASE}/{self.other}/insights").status_code, 404)
        self.assertEqual(self.client.get(self.detail + "/vault").status_code, 422)
        self.assertEqual(self.client.post(BASE).status_code, 405)
        self.assertNotIn(limited.split(".")[-1], "".join(p.read_text() for p in grants.directory().glob("*")))
        self.assertNotIn(limited, redact_text("grant=" + limited))
        grants.revoke(UUID(limited.split(".")[1]))
        self.assertEqual(self.client.get(BASE).status_code, 401)
        self.client.headers["Authorization"] = "Bearer " + self.secret[:-2] + "!!"
        self.assertEqual(self.client.get(BASE).status_code, 401)
        del self.client.headers["Authorization"]
        self.assertEqual(self.client.get(BASE).status_code, 401)
        self.mapping.assert_not_awaited()

    def test_reveal_fails_closed(self):
        self.db.commit.side_effect = RuntimeError("unavailable")
        response = self.client.get(self.detail + "/transcript", headers=REVEAL)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("Aria", response.text)
        self.db.rollback.assert_awaited_once()
        self.assertEqual(self.events(), [])
        self.mapping.side_effect = ValueError("bad key")
        self.assertEqual(self.client.get(BASE, headers=REVEAL).status_code, 503)
        self.assertEqual(self.client.get(BASE).status_code, 200)
