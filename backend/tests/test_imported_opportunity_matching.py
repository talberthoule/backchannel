"""Run the opportunity query and writes against a real, isolated SQL database."""

import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session as DatabaseSession

from app.models import Offering, Question, Session
from app.services.agents import opportunity_specialist as specialist


class ImportedOpportunityMatchingTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_new_eligible_rows_reach_the_model_or_receive_a_match(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (Session, Question, Offering):
            model.__table__.create(engine)
        with DatabaseSession(engine, expire_on_commit=False) as db:
            meeting = Session(name="New sale", meeting_type="client_sales")
            other = Session(name="Unrelated meeting")
            db.add_all([meeting, other])
            db.flush()

            def item(text, session=meeting, kind="opportunity", **kwargs):
                return Question(session_id=session.id, question=text, item_type=kind, **kwargs)

            new = item("Migrate the archive")
            older = item("Unrelated older opportunity")
            protected = [
                item("Different session", session=other),
                item("Question only", kind="question"),
                item("Already dismissed", dismissed=True),
                item("Previous match", offering_match="Keep this"),
            ]
            db.add_all([new, older, *protected])
            db.add(Offering(vendor="Acme", category="Storage", product_name="Archive transfer"))
            db.commit()

            @asynccontextmanager
            async def connection():
                # Use synchronous SQLite behind the three awaitable DB methods.
                yield SimpleNamespace(
                    get=AsyncMock(side_effect=db.get),
                    execute=AsyncMock(side_effect=db.execute),
                    commit=AsyncMock(side_effect=db.commit),
                )

            response = [
                {"id": str(older.id), "offering_match": "Wrong row"},
                {"id": [], "offering_match": "Malformed ID"},
                {"id": str(new.id), "offering_match": "  "},
                {"id": str(new.id), "offering_match": "Acme Archive transfer"},
            ]
            with (
                patch.object(specialist, "async_session", connection),
                patch.object(specialist, "generate_text", return_value=json.dumps(response)) as generate,
            ):
                updates = await specialist.run_opportunity_specialist_cycle(
                    meeting.id, model_override="endpoint:office:matcher",
                    opportunity_ids=[q.id for q in [new, *protected]],
                )

            prompt = generate.await_args.kwargs["system"] + generate.await_args.args[1]
            self.assertIn(new.question, prompt)
            self.assertIn("Archive transfer", prompt)
            for q in [older, *protected]:
                self.assertNotIn(q.question, prompt)
            self.assertEqual([str(new.id)], [op["id"] for op in updates])
            db.expire_all()
            self.assertEqual("Acme Archive transfer", new.offering_match)
            self.assertEqual(1, new.revision_count)
            self.assertEqual("", older.offering_match)
            self.assertEqual("Keep this", protected[-1].offering_match)
