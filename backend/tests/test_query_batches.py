"""Exercise bounded database reads with disposable fictional sessions."""

import io
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import UploadFile
from sqlalchemy import create_engine
from sqlalchemy.orm import Session as Database

from app.models import Base, KnowledgeRecord, Offering, Question, Session, TranscriptEntry
from app.routers import chat, imports, knowledge, offerings
from app.services import insight_refiner, transcription_jobs
from app.services.pii import shield, vault
from app.services.pii.reveal_middleware import _reveal_list


class QueryBatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.rows = Database(engine, expire_on_commit=False)
        self.addCleanup(self.rows.close)
        self.db = MagicMock(
            execute=AsyncMock(side_effect=self.rows.execute), add=self.rows.add,
            commit=AsyncMock(side_effect=self.rows.commit), expunge=self.rows.expunge,
        )
        self.sid = uuid.uuid4()
        self.addCleanup(vault.reset_keys_for_tests)

    async def test_many_meetings_read_one_cursor_and_close_it_on_truncation(self):
        ids = [uuid.uuid4() for _ in range(20)]
        for i, sid in enumerate(ids):
            self.rows.add(Session(id=sid, name=f"Library {i}"))
        self.rows.commit()
        cursor = MagicMock(close=AsyncMock())

        def lines():
            yield (ids[-1], None, "A" * (chat.CONTEXT_BUDGET_CHARS + 1))
            raise AssertionError("Fetched text beyond budget")

        cursor.__aiter__.return_value = lines()
        self.db.stream = AsyncMock(return_value=cursor)
        data, _ = await chat._chat_context(self.db, chat._ChatTokens(ids))
        self.assertEqual(len(data), 20)
        self.assertEqual(self.db.execute.await_count, 4)
        cursor.close.assert_awaited_once()
        self.assertIn("[truncated]", chat.build_chat_prompt(data, []))
        self.assertNotIn("raw_text", str(self.db.stream.await_args.args[0]))

    async def test_cold_list_does_one_scoped_query_and_skips_plain_rows(self):
        other = uuid.uuid4()
        payload = [{"id": str(owner), "name": "[PERSON_1]"} for owner in (self.sid, other)]
        payload.extend([{"id": str(uuid.uuid4()), "name": "plain"}, {"id": "bad", "name": "[PERSON_1]"}])
        result = MagicMock()
        result.all.return_value = [(self.sid, "[PERSON_1]", "Alice"), (other, "[PERSON_1]", "Bob")]
        self.db.execute = AsyncMock(return_value=result)
        with patch.object(vault, "decrypt", side_effect=lambda v: v):
            counts = await _reveal_list(self.db, payload)
        self.assertEqual([row["name"] for row in payload], ["Alice", "Bob", "plain", "[PERSON_1]"])
        self.assertEqual(counts, {self.sid: 1, other: 1})
        self.db.execute.assert_awaited_once()
        params = self.db.execute.await_args.args[0].compile().params
        self.assertCountEqual(next(iter(params.values())), [(self.sid, "[PERSON_1]"), (other, "[PERSON_1]")])

    async def test_editable_batch_excludes_operator_questions_and_other_sessions(self):
        questions = [
            Question(session_id=owner, question="Example", item_type=kind)
            for owner, kind in [(self.sid, "question"), (self.sid, "asked"), (uuid.uuid4(), "question")]
        ]
        self.rows.add_all(questions)
        self.rows.commit()
        found = await insight_refiner.editable_questions(self.db, self.sid, [q.id for q in questions])
        self.assertEqual(found, {str(questions[0].id): questions[0]})
        self.db.execute.assert_awaited_once()

    async def test_uploads_ignore_existing_and_repeated_rows_and_keep_first_value(self):
        self.rows.add(Offering(vendor="Example", product_name="Existing", category="Test"))
        self.rows.add(KnowledgeRecord(source_id=self.sid, title="Existing", body="old"))
        self.rows.commit()
        products = b"vendor,product_name\nExample,Existing\nExample,New\nExample,New\n"
        records = b"title,body\nExisting,changed\nNew,first\nNew,second\n"
        expected = {"created": 1, "skipped": 2, "total_rows": 3}
        result = await offerings.import_offerings(UploadFile(io.BytesIO(products), filename="a.csv"), self.db)
        self.assertEqual(result, expected)
        with patch.object(knowledge, "_get_source_or_404"), patch.object(knowledge, "_require_user_source"):
            result = await knowledge.import_records(
                self.sid, UploadFile(io.BytesIO(records), filename="a.csv"), self.db
            )
        self.assertEqual(result, expected)
        self.assertEqual(self.db.execute.await_count, 2)
        self.assertEqual(self.rows.query(KnowledgeRecord).filter_by(title="New").one().body, "first")

    async def test_replay_checks_versions_before_delete_and_rolls_back_invalid_tokens(self):
        job = transcription_jobs.TranscriptionJob(self.sid, "retranscription", "fake", 1)
        turn = imports._Turn("auto_unknown", 2000, "example", False, {}, None)
        draft = SimpleNamespace(turns=[turn], wav=None)
        self.db.scalar = AsyncMock(return_value="completed")
        self.db.rollback = AsyncMock()
        with (
            patch.object(shield, "protect_text", return_value="[PERSON_1]"),
            patch.object(imports, "transcript_versions", return_value=[("same", "new")]),
            patch.object(vault, "invalidate") as invalidate,
        ):
            with self.assertRaisesRegex(ValueError, "transcript changed"):
                await imports.save_audio_draft(self.db, draft, job, versions=[("same", "old")])
        self.assertTrue(all(not stmt.args[0].is_delete for stmt in self.db.execute.await_args_list))
        self.db.rollback.assert_awaited_once()
        self.db.commit.assert_not_awaited()
        invalidate.assert_called_once_with(self.sid)

    async def test_segment_order_uses_one_sequence_lookup(self):
        turns = [imports._Turn("auto_unknown", 2000, str(i), False, {}, None) for i in range(55)]
        with (
            patch.object(shield, "protect_text", side_effect=lambda db, sid, text: text),
            patch.object(imports, "get_next_sequence", return_value=17) as sequence,
        ):
            await imports._persist_diarized_segments(turns, self.sid, self.db)
        sequence.assert_awaited_once()
        entries = self.rows.query(TranscriptEntry).order_by(TranscriptEntry.sequence).all()
        self.assertEqual([(r.sequence, r.text) for r in entries], [(17 + i, str(i)) for i in range(55)])
