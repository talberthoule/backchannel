import asyncio
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
import uuid
from unittest.mock import ANY, AsyncMock, Mock, patch

from fastapi import BackgroundTasks

from app.routers import imports
from app.routers.imports import _diarize_pcm, _transcribe_audio_diarized, import_audio


class FakeUpload:
    filename = "recording.wav"

    def __init__(self):
        self.file = io.BytesIO(b"audio")


class RecordingStagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancellation_while_writing_retains_private_file_for_cleanup(self):
        draft = Mock(wav=None)
        started, resume = threading.Event(), threading.Event()
        write = imports._stage_wav

        def paused_write(*args):
            started.set()
            self.assertTrue(resume.wait(5))
            return write(*args)

        with (
            TemporaryDirectory() as folder,
            patch.object(imports, "data_dir", return_value=Path(folder)),
            patch.object(imports, "_stage_wav", side_effect=paused_write),
        ):
            task = asyncio.create_task(imports._stage_recording(draft, uuid.uuid4(), bytes(1600)))
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            task.cancel()
            resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(b"RIFF", draft.wav.read_bytes()[:4])
            if os.name == "posix":
                self.assertEqual(0, draft.wav.stat().st_mode & 0o077)
            draft.wav.unlink()

    async def test_failed_wav_write_leaves_no_partial_audio(self):
        with (
            TemporaryDirectory() as folder,
            patch.object(imports, "data_dir", return_value=Path(folder)),
            patch.object(imports, "make_wav_header", side_effect=OSError),
        ):
            with self.assertRaises(OSError):
                imports._stage_wav(uuid.uuid4(), bytes(1600))
            self.assertFalse(list(Path(folder).rglob("*.wav")))


class AudioImportRuntimeBoundaryTests(unittest.TestCase):
    def test_audio_import_returns_a_queued_job_before_transcription_starts(self):
        session_id = uuid.uuid4()
        background_tasks = BackgroundTasks()
        transcribe = AsyncMock(return_value=1)

        with (
            patch("app.routers.imports._transcribe_audio_diarized", new=transcribe),
            patch(
                "app.routers.imports.get_transcription_runtime_config",
                new=AsyncMock(return_value=Mock(batch_model_id="local-whisper-base")),
            ),
        ):
            result = asyncio.run(
                import_audio(session_id, FakeUpload(), background_tasks, object())
            )

        self.assertEqual("queued", result["status"])
        self.assertEqual("local-whisper-base", result["model_id"])
        self.assertEqual(1, len(background_tasks.tasks))
        transcribe.assert_not_awaited()
        background_tasks.tasks[0].args[2].cleanup()

    def test_only_audio_import_endpoint_disables_sortformer_probe(self):
        session_id = uuid.uuid4()
        db = object()
        background_tasks = BackgroundTasks()

        class SessionContext:
            async def __aenter__(self):
                self.db = AsyncMock()
                return self.db

            async def __aexit__(self, *_args):
                return False

        with (
            patch(
                "app.routers.imports._transcribe_audio_diarized",
                new=AsyncMock(return_value=1),
            ) as transcribe,
            patch(
                "app.routers.imports.get_transcription_runtime_config",
                new=AsyncMock(return_value=Mock(batch_model_id="model")),
            ),
        ):
            asyncio.run(import_audio(session_id, FakeUpload(), background_tasks, db))
            with (
                patch("app.routers.imports.async_session", return_value=SessionContext()),
                patch("app.routers.imports.prepare_audio", return_value=Mock(wav=None)) as prepare,
                patch("app.routers.imports.save_audio_draft", return_value=1),
            ):
                asyncio.run(background_tasks())

        prepare.assert_awaited_once_with(ANY, probe_sortformer=False)
        self.assertFalse(transcribe.await_args.args[0].exists())
        transcribe.assert_awaited_once_with(
            ANY,
            "wav",
            session_id,
            ANY,
            model_id="model",
            persist_audio=True,
            probe_sortformer=False,
            cancel_check=ANY,
            entry_callback=ANY,
            commit=False,
            draft=ANY,
        )

        with (
            patch("app.routers.imports.convert_to_pcm16", return_value=b"pcm"),
            patch(
                "app.routers.imports.get_diarizer_runtime_config",
                new=AsyncMock(side_effect=RuntimeError("stop after runtime config")),
            ) as runtime_config,
            self.assertRaisesRegex(RuntimeError, "stop after runtime config"),
        ):
            asyncio.run(_transcribe_audio_diarized(b"audio", "wav", session_id, db))

        runtime_config.assert_awaited_once_with(db, probe_sortformer=True)

    def test_conversion_and_diarization_run_off_event_loop_thread(self):
        session_id = uuid.uuid4()
        db = AsyncMock()
        query_result = Mock()
        query_result.scalars.return_value.all.return_value = []
        db.execute.return_value = query_result
        main_thread = threading.get_ident()
        worker_threads = []

        def convert(*_args):
            worker_threads.append(threading.get_ident())
            return b"pcm"

        def diarize(*_args):
            worker_threads.append(threading.get_ident())
            return []

        runtime = Mock(
            effective_live_diarizer="lightweight",
            speaker_similarity_threshold=0.68,
        )
        transcription = Mock(batch_model_id="local-whisper-base")
        with (
            patch("app.routers.imports.convert_to_pcm16", side_effect=convert),
            patch(
                "app.routers.imports.get_diarizer_runtime_config",
                new=AsyncMock(return_value=runtime),
            ),
            patch(
                "app.routers.imports.create_diarizer",
                return_value=Mock(feed_audio=diarize),
            ),
            patch(
                "app.routers.imports.get_transcription_runtime_config",
                new=AsyncMock(return_value=transcription),
            ),
            patch("app.routers.imports.create_transcriber", return_value=object()),
            patch("app.routers.imports.flush_diarizer_segments", return_value=[]),
            patch(
                "app.routers.imports._persist_diarized_segments",
                new=AsyncMock(return_value=0),
            ),
        ):
            asyncio.run(
                _transcribe_audio_diarized(
                    b"audio",
                    "wav",
                    session_id,
                    db,
                )
            )

        self.assertGreaterEqual(len(worker_threads), 2)
        self.assertTrue(all(thread != main_thread for thread in worker_threads))

    def test_each_diarizer_chunk_is_a_separate_event_loop_handoff(self):
        session_id = uuid.uuid4()
        db = AsyncMock()
        query_result = Mock()
        query_result.scalars.return_value.all.return_value = []
        db.execute.return_value = query_result
        pcm = b"x" * 6400
        diarizer = Mock()
        diarizer.feed_audio.return_value = []
        handed_off = []

        async def run_inline(function, *args, **kwargs):
            handed_off.append(function)
            return function(*args, **kwargs)

        with (
            patch("app.routers.imports.convert_to_pcm16", return_value=pcm),
            patch(
                "app.routers.imports.get_diarizer_runtime_config",
                new=AsyncMock(
                    return_value=Mock(
                        effective_live_diarizer="lightweight",
                        speaker_similarity_threshold=0.68,
                    )
                ),
            ),
            patch("app.routers.imports.create_diarizer", return_value=diarizer) as create,
            patch("app.routers.imports.flush_diarizer_segments", return_value=[]),
            patch(
                "app.routers.imports.get_transcription_runtime_config",
                new=AsyncMock(return_value=Mock(batch_model_id="local-whisper-base")),
            ),
            patch("app.routers.imports.create_transcriber", return_value=object()),
            patch(
                "app.routers.imports._persist_diarized_segments",
                new=AsyncMock(return_value=0),
            ),
            patch("app.routers.imports.asyncio.to_thread", new=AsyncMock(side_effect=run_inline)),
        ):
            asyncio.run(_transcribe_audio_diarized(b"audio", "wav", session_id, db))

        self.assertIn(create, handed_off)
        feed_handoffs = [function for function in handed_off if function is diarizer.feed_audio]
        self.assertEqual(2, len(feed_handoffs))

    def test_a_flushed_segment_keeps_its_end_of_audio_fallback_position(self):
        diarizer = Mock()
        diarizer.feed_audio.return_value = []
        flushed = Mock(start_sample=None, pcm_bytes=b"x" * 3200)

        with patch(
            "app.routers.imports.flush_diarizer_segments",
            return_value=[flushed],
        ):
            result = asyncio.run(_diarize_pcm(b"x" * 6400, diarizer))

        self.assertEqual(1600, result[0].start_sample)


if __name__ == "__main__":
    unittest.main()
