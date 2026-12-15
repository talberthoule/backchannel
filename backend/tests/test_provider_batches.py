import asyncio
import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.services import briefing_synthesis as briefing, speaker_revalidation as speaker, token_usage


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_usage_is_per_task_and_limited_to_the_intended_session_and_source(self):
        session = uuid.uuid4()

        async def work(count):
            usage = SimpleNamespace(input_tokens=count, output_tokens=4, total_tokens=count + 4)
            with token_usage.capture_usage(session, "fixture") as totals:
                await asyncio.sleep(0)
                token_usage._tally(uuid.uuid4(), "fixture", usage)
                token_usage._tally(session, "other", usage)
                token_usage._tally(session, "fixture", usage)
                await asyncio.sleep(0)
            token_usage._tally(session, "fixture", usage)
            return totals

        results = await asyncio.gather(work(1), work(2))
        self.assertEqual(results, [[1, 4, 5], [2, 4, 6]])

    async def test_plan_is_shared_and_each_speaker_batch_has_its_own_transaction(self):
        run = SimpleNamespace(id=uuid.uuid4(), session_id=uuid.uuid4())
        ids = [uuid.uuid4() for _ in range(5)]
        contexts, seen = [], []
        active = peak = 0

        def db():
            session = AsyncMock()
            session.get.return_value = SimpleNamespace(run_id=run.id, status="queued")
            session.__aenter__.return_value = session
            contexts.append(session)
            return session

        async def work(session, owner, batch, *, plan):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            seen.append((session, plan))
            await asyncio.sleep(0)
            active -= 1

        plan = SimpleNamespace(primary="hosted")
        with (
            patch.object(speaker, "async_session", side_effect=db),
            patch.object(speaker, "_plan", return_value=plan) as prepare,
            patch.object(speaker, "_run_batch", side_effect=work),
        ):
            await speaker._insight_windows(run, ids)
        prepare.assert_awaited_once()
        self.assertEqual(peak, 2)
        self.assertEqual(len(set(session for session, _ in seen)), len(ids))
        self.assertTrue(all(value is plan for _, value in seen))
        for session in contexts[1:]:
            self.assertTrue(session.get.await_args.kwargs["with_for_update"])

    def test_context_budget_preserves_encoded_size_and_newest_items(self):
        items = [{"title": f"Item {i}", "summary": 'A "quote" \n \u00e9'} for i in range(60)]
        options = dict(ensure_ascii=False, separators=(",", ":"))
        def render(rows):
            return json.dumps({"items": rows, "truncated": len(rows) < len(items)}, **options)

        complete = render(items)
        with patch.object(briefing.json, "dumps", wraps=json.dumps) as dumps:
            self.assertEqual(briefing._bounded_json(items, len(complete)), complete)
            self.assertEqual(dumps.call_count, len(items))
        for count in (1, 2, 13, 49, 59):
            expected = render(items[-count:])
            self.assertEqual(briefing._bounded_json(items, len(expected)), expected)
        self.assertEqual(briefing._bounded_json(items, len(complete) - 1), render(items[1:]))

    def test_matching_signal_history_uses_one_identity_per_item(self):
        from datetime import datetime, timezone
        section = briefing.SIGNAL_HISTORY_SECTIONS[0]
        saved = [{"title": f"Example {i}", "section": section} for i in range(100)]
        signal = Mock()
        signal.model_dump.return_value = {
            "title": "EXAMPLE 3!", "summary": "", "rationale": "", "owner": "",
            "status": "", "evidence_refs": [],
        }
        output = SimpleNamespace(**{key: [] for key in briefing.SIGNAL_HISTORY_SECTIONS})
        setattr(output, section, [signal] * 15)
        with patch.object(briefing, "_signal_identity", wraps=briefing._signal_identity) as identify:
            merged = briefing._merge_signal_history(saved, output, datetime.now(timezone.utc), "test")
        self.assertEqual(identify.call_count, len(saved) + 15)
        self.assertEqual(merged[-1]["count"], 15)
