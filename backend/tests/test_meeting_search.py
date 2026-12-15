import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from fastapi import Response
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session as Database

from app.models import Question, Session, TranscriptEntry
from app.routers.sessions import find_meetings
from app.services.meeting_search import MeetingSearch, _statement


class MeetingSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for table in (Session, Question, TranscriptEntry):
            table.__table__.create(engine)
        self.db = Database(engine)
        self.addCleanup(self.db.close)
        self.one = Session(name="Harbor review", state="completed", created_at=datetime(2025, 10, 1, tzinfo=timezone.utc))
        self.two = Session(name="Status", state="completed", created_at=datetime(2025, 10, 2, tzinfo=timezone.utc))
        self.live = Session(name="Harbor current", state="active")
        self.db.add_all([self.one, self.two, self.live])
        self.db.flush()

    async def search(self, query="", mode="all", **kwargs):
        self.db.flush()
        params = MeetingSearch(query=query, mode=mode, **kwargs)
        _statement(params).compile(dialect=postgresql.dialect())
        db = AsyncMock()
        db.get_bind = self.db.get_bind
        db.execute.side_effect = self.db.execute
        response = Response()
        page = await find_meetings(params, response, db)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return page

    async def test_sources_snippets_and_privacy(self):
        tx = TranscriptEntry(session=self.two, text="Intro " * 150 + "Harbor 50%_off [PERSON_1]", raw_text="confidential")
        answer = Question(session=self.one, question="Where?", answered=True, answer_summary="Harbor")
        self.db.add_all([
            tx, answer, Question(session=self.one, question="Harbor", dismissed=True),
            TranscriptEntry(session=self.live, text="Harbor"),
        ])
        hits = (await self.search("  HARBOR ")).matches
        self.assertEqual({r.id for r in hits}, {self.one.id, tx.id, answer.id})
        self.assertEqual(hits[0].kind, "transcript")
        self.assertIn("Harbor", hits[0].snippet)
        self.assertLess(len(hits[0].snippet), 270)
        self.assertNotIn("confidential", hits[0].model_dump_json())
        self.assertFalse((await self.search("confidential")).matches)
        self.assertEqual(len((await self.search("%_")).matches), 1)
        self.assertEqual([r.id for r in (await self.search()).matches], [self.two.id, self.one.id])

    async def test_visible_context_and_unicode_collation(self):
        self.db.add(Question(session=self.one, item_type="signal", question="High risk", source_context="Road closed"))
        self.assertEqual((await self.search("road")).matches[0].snippet, "Road closed")
        query = MeetingSearch(query="\u00fcber")
        sql = str(_statement(query, use_icu=True).compile(dialect=postgresql.dialect()))
        self.assertIn('COLLATE "und-x-icu"', sql)
        self.assertNotIn(query.query, sql)

    async def test_open_includes_pending_followup(self):
        self.db.add_all([
            Question(session=self.two, question="Resolved?", answered=True),
            Question(session=self.two, question="What now?", answered=True, needs_followup=True,
                     followup_question="Who owns this?"),
            Question(session=self.two, question="Dropped?", dismissed=True),
            Question(session=self.one, question="When?"),
            Question(session=self.one, question="Plan", item_type="action_item"),
        ])
        hits = (await self.search(mode="questions")).matches
        self.assertEqual([h.snippet for h in hits], ["Who owns this?", "When?"])

    async def test_repeated_actions_require_distinct_completed_meetings(self):
        for meeting, text in [
            (self.one, "Draft   slides."), (self.two, "draft slides"),
            (self.one, "Pay $9"), (self.one, "Pay $9"), (self.two, "Pay $90"),
            (self.live, "Pay $9"), (self.one, "Call [PERSON_1]"), (self.two, "Call [PERSON_1]"),
        ]:
            self.db.add(Question(session=meeting, item_type="action_item", question=text))
        self.db.add(Question(session=self.two, item_type="action_item", question="Pay $9", dismissed=True))
        self.assertEqual(len((await self.search(mode="commitments")).matches), 7)
        hits = (await self.search("draft", "recurring")).matches
        self.assertEqual([h.session_id for h in hits], [self.two.id, self.one.id])
        self.assertEqual([h.meetings for h in hits], [2, 2])
        self.assertEqual(len((await self.search(mode="recurring")).matches), 2)

    async def test_branch_filters_retain_visibility_priority_and_literal_wildcards(self):
        visible = Question(session=self.one, question="Plan", answered=True, answer_summary="Cost 20%_",
                           rationale="Cost alternate", source_context="Cost context")
        pending = Question(session=self.one, question="Cost", needs_followup=True,
                           followup_question="Check terms", answered=True)
        self.db.add_all([
            visible, pending,
            Question(session=self.one, question="Other", answered=False, answer_summary="Cost hidden",
                     needs_followup=False, followup_question="Cost hidden"),
        ])
        hits = (await self.search("cost")).matches
        self.assertEqual({row.snippet for row in hits}, {"Cost", "Cost 20%_"})
        self.assertFalse((await self.search("cost", "questions")).matches)
        self.assertEqual((await self.search("terms", "questions")).matches[0].id, pending.id)
        self.assertEqual((await self.search("20%_")).matches[0].id, visible.id)

    async def test_stable_pages_and_validation(self):
        first = await self.search(limit=1)
        last = await self.search(limit=1, offset=1)
        self.assertTrue(first.has_more)
        self.assertFalse(last.has_more)
        self.assertNotEqual(first.matches[0].id, last.matches[0].id)
        for args in [{"limit": 51}, {"offset": -1}, {"query": "a" * 161}, {"mode": "bad"}, {"query": "\0"}]:
            with self.assertRaises(ValidationError):
                MeetingSearch(**args)
