"""Exercise live diagnostics without exposing any real meeting data."""
import json
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.services.agents.activity import classify_error
from app.services.agents.consolidated_analyst import ConsolidatedAnalystAgent
from app.services.agents.objection_handler import ObjectionHandlerAgent
from app.services.briefing_synthesis import _failure_text
from app.services.ordered_transcription import OrderedTranscriptionQueue
from app.services.provider_errors import provider_error_to_http
from app.services.transcript_processor import TranscriptBuffer
from app.ws import audio_handler


PRIVATE = "FictionalSensitiveMarker78"


class LiveDiagnosticPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_deferred_and_attributed_segments(self):
        speaker = SimpleNamespace(id=uuid.uuid4(), name=PRIVATE, speaker_type="external")
        orchestrator = SimpleNamespace(speakers=[{"id": str(speaker.id)}], feed_transcript=AsyncMock())
        db = MagicMock()
        db.__aenter__.return_value = db
        db.execute = AsyncMock(return_value=MagicMock())
        db.commit = AsyncMock()

        def assign_defaults(entry):
            entry.id = uuid.uuid4()
            entry.timestamp = datetime.now(timezone.utc)

        db.add.side_effect = assign_defaults
        deduper = MagicMock()
        deduper.admit.side_effect = [False, True, True]
        with (
            patch.object(audio_handler, "async_session", return_value=db),
            patch.object(audio_handler.shield, "protect_text", new=AsyncMock(return_value=PRIVATE)),
            patch.object(audio_handler, "build_transcript_deduper", return_value=deduper),
            patch.object(audio_handler, "_should_defer_new_speaker", side_effect=[True, False]),
            patch.object(audio_handler, "resolve_existing_auto_speaker", return_value=speaker),
            patch.object(audio_handler, "get_next_sequence", return_value=1),
            self.assertLogs(audio_handler.logger) as logs,
        ):
            emit = audio_handler._create_transcript_emitter(uuid.uuid4(), AsyncMock(), orchestrator, [])
            for _ in range(3):
                await emit("auto_1", b"pcm", PRIVATE)

        orchestrator.feed_transcript.assert_awaited_once_with(
            PRIVATE, PRIVATE, str(speaker.id), speaker_type="external"
        )
        self.assertNotIn(PRIVATE, "\n".join(logs.output))

    async def test_flush_logs_no_fragments(self):
        emit = AsyncMock()
        buffer = TranscriptBuffer(on_flush=emit)
        with self.assertLogs("app.services.transcript_processor", level="DEBUG") as logs:
            await buffer.add(PRIVATE + ".")
        emit.assert_awaited_once()
        self.assertNotIn(PRIVATE, "\n".join(logs.output))

    async def test_queue_reports_failures_without_exception_messages_or_tracebacks(self):
        transcribe = AsyncMock(side_effect=[ValueError(PRIVATE), PRIVATE])
        queue = OrderedTranscriptionQueue(
            transcribe=transcribe, emit=AsyncMock(side_effect=RuntimeError(PRIVATE)),
            on_failure=AsyncMock(side_effect=KeyError(PRIVATE)), max_concurrency=1,
        )
        with self.assertLogs("app.services.ordered_transcription", level="WARNING") as logs:
            for _ in range(2):
                queue.add("auto_1", b"audio")
            await queue.drain()
        self.assertEqual(queue.stats["failed"], 2)
        output = "\n".join(logs.output)
        self.assertNotIn(PRIVATE, output)
        for kind in ("ValueError", "RuntimeError", "KeyError"):
            self.assertIn(kind, output)

    async def test_invalid_output_cannot_echo_the_prompt_in_activity_or_logs(self):
        for agent, args in (
            (ObjectionHandlerAgent(), ("speech", [], [])),
            (ConsolidatedAnalystAgent(), ("speech", [], "", [])),
        ):
            module = type(agent).__module__
            error = json.JSONDecodeError(PRIVATE, PRIVATE, 0)
            with (
                self.subTest(module=module),
                patch(module + ".generate_json", side_effect=error),
                self.assertLogs(module) as logs,
            ):
                self.assertEqual(await agent.run_cycle(*args), [])
                agent._parse_response([{"question": [PRIVATE]}], set())
            self.assertEqual(agent.last_outcome["kind"], "parse_failed")
            self.assertNotIn(PRIVATE, str(agent.last_outcome))
            self.assertNotIn(PRIVATE, "\n".join(logs.output))

    def test_briefing_failure_excludes_provider_input(self):
        result = _failure_text("gpt-5", ValueError(PRIVATE))
        self.assertNotIn(PRIVATE, result)
        self.assertIn("ValueError", result)

    def test_truncation_preserves_the_reason_without_provider_data(self):
        error = RuntimeError(PRIVATE + " hit its output limit before finishing the reply.")
        result = classify_error(error)
        self.assertEqual(result["kind"], "truncated")
        self.assertIn("output limit", result["detail"])
        self.assertNotIn(PRIVATE, str(result))

    def test_activity_retains_http_status_without_url_or_body(self):
        request = httpx.Request("POST", "https://example.invalid/?key=" + PRIVATE)
        error = httpx.HTTPStatusError(PRIVATE, request=request, response=httpx.Response(403))
        result = classify_error(error)
        self.assertEqual(result["kind"], "refusal")
        self.assertIn("403", result["detail"])
        self.assertNotIn(PRIVATE, str(result))
        self.assertNotIn(PRIVATE, str(classify_error(RuntimeError(PRIVATE))))

    def test_provider_reply_and_request_are_omitted_from_http_errors(self):
        request = httpx.Request("POST", "https://example.invalid/?key=" + PRIVATE)
        for status in (401, 429, 500):
            with self.subTest(status=status):
                response = httpx.Response(status, json={"error": {"message": PRIVATE}})
                error = httpx.HTTPStatusError(PRIVATE, request=request, response=response)
                with self.assertLogs("app.services.provider_errors") as logs:
                    result = provider_error_to_http("openai-compatible", error)
                self.assertIn(str(status), result.detail)
                self.assertNotIn(PRIVATE, result.detail)
                self.assertNotIn(PRIVATE, "\n".join(logs.output))
