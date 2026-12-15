"""Concurrency limits and cancellation without a provider or a sound device."""

import asyncio
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.routers import imports, sessions
from app.services import audio_echo, transcription_jobs as jobs
from app.services.agents.activity import ActivityRegistry
from app.services.batch_transcriber import BatchTranscriber, TranscriptionError
from app.services.local_transcriber import LocalTranscriber


def _segments():
    return [(SimpleNamespace(pcm_bytes=bytes([n])), False, {}) for n in range(9)]


class ImportScheduling(unittest.IsolatedAsyncioTestCase):
    async def test_cloud_window_preserves_order_and_skips_failure(self):
        provider = Mock(spec=BatchTranscriber)
        first_window = asyncio.Event()
        started = []

        async def process(pcm):
            n = pcm[0]
            started.append(n)
            if n == 0:
                await asyncio.wait_for(first_window.wait(), timeout=2)
                self.assertEqual(started, [0, 1, 2])
            if n == 1:
                raise TranscriptionError("test")
            if n == 2:
                first_window.set()
            return str(n)

        provider.transcribe_segment.side_effect = process
        results = imports._ordered_transcriptions(_segments(), provider, None)
        self.assertEqual([value async for _, value in results],
                         ["0", None, "2", "3", "4", "5", "6", "7", "8"])

    async def test_close_drains_lookahead_without_starting_more_work(self):
        provider = Mock(spec=BatchTranscriber)
        stopped = []
        async def process(pcm):
            if not pcm[0]:
                await asyncio.sleep(0)
                return "first"
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(pcm[0])
        provider.transcribe_segment.side_effect = process
        async with aclosing(imports._ordered_transcriptions(_segments(), provider, None)) as results:
            await anext(results)
        self.assertCountEqual(stopped, [1, 2])
        self.assertEqual(provider.transcribe_segment.await_count, 3)

    async def test_local_no_lookahead_and_cancel_stops_dispatch(self):
        provider = Mock(spec=LocalTranscriber)
        check = Mock()
        async with aclosing(imports._ordered_transcriptions(_segments(), provider, check)) as results:
            await anext(results)
            check.side_effect = jobs.JobCanceled()
            with self.assertRaises(jobs.JobCanceled):
                await anext(results)
        self.assertEqual(provider.transcribe_segment.await_count, 1)

    async def test_queue_stats_ignore_repeats_and_coalesce_changes(self):
        ws = AsyncMock()
        activity = ActivityRegistry(uuid.uuid4(), ws, [])
        for _ in range(100):
            activity.queue_diarization(queued=0, shed=0)
            await activity.update_call(transcription={"jobs": 0})
        self.assertIsNone(activity._pending_emit)
        ws.send_json.assert_not_awaited()
        activity.queue_diarization(queued=1, shed=0)
        task = activity._pending_emit
        for n in range(2, 100):
            activity.queue_diarization(queued=n, shed=0)
        self.assertIs(task, activity._pending_emit)
        await task
        ws.send_json.assert_awaited_once()
        self.assertEqual(ws.send_json.await_args.args[0]["data"]["call"]["diarization"]["queued"], 99)
        activity.queue_diarization(queued=0, shed=1)
        await activity.close()
        self.assertTrue(activity.snapshot()["call"]["degraded"])


class BoundedStorage(unittest.TestCase):
    def test_recent_status_survives_while_old_completed_jobs_are_pruned(self):
        with patch.object(jobs, "_jobs", {}), patch.object(jobs, "_HISTORY_LIMIT", 2):
            active, old, canceled, failed = [
                jobs.create_job(uuid.uuid4(), "audio_import", "model", 1) for _ in range(4)
            ]
            active.cancel()
            old.complete()
            canceled.mark_canceled()
            failed.fail("error")
            self.assertIsNone(jobs.get_job(old.session_id))
            for job in (active, canceled, failed):
                self.assertIs(job, jobs.get_job(job.session_id))

    def test_mixdown_is_atomic_shared_and_failure_keeps_previous_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mic, system, out = [root / name for name in ("mic.wav", "system.wav", "clean.wav")]
            mic.touch()
            system.touch()
            def build(_mic, _system, path):
                self.assertNotEqual(out, path)
                path.write_bytes(b"finished")

            def run(_):
                return audio_echo.cached_mix(mic, system, out)
            with patch.object(audio_echo, "build_echo_cancelled_mix", side_effect=build) as make:
                with ThreadPoolExecutor(max_workers=6) as pool:
                    self.assertEqual(list(pool.map(run, range(12))), [out] * 12)
                make.assert_called_once()
            with (
                patch.object(audio_echo, "build_echo_cancelled_mix", side_effect=RuntimeError),
            ):
                os.utime(out, (1, 1))
                with self.assertRaises(RuntimeError):
                    run(None)
            self.assertEqual(out.read_bytes(), b"finished")
            self.assertCountEqual(root.iterdir(), [mic, system, out])

    def test_playback_refuses_outside_path_and_falls_back_for_missing_track(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sessions, "data_dir", return_value=Path(tmp)):
            root = Path(tmp) / "recordings"
            root.mkdir()
            (Path(tmp) / "outside.wav").touch()
            sessions.data_dir.return_value = root
            wav = root / "mixed.wav"
            wav.touch()
            self.assertEqual(sessions._playback_file(wav.name, "missing.wav", "sys.wav", False), wav)
            with self.assertRaises(sessions.HTTPException) as caught:
                sessions._playback_file("../outside.wav", None, None, True)
            self.assertEqual(caught.exception.status_code, 404)
