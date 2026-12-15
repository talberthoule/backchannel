"""Real WAV alignment and backpressure tests for the live recorder."""

import asyncio
import os
import threading
import unittest
import uuid
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.services.audio_store import SegmentAudioWriter
from app.ws.audio_persistence import SegmentRecorder


class RecorderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        data = patch.dict(os.environ, DATA_DIR=temp.name)
        data.start()
        self.addCleanup(data.stop)
        self.recorder = SegmentRecorder(uuid.uuid4(), 1)

    def pcm(self, path):
        with wave.open(str(self.root / path)) as stream:
            return stream.readframes(stream.getnframes())

    async def test_mic_only_never_opens_auxiliary_files(self):
        # No second or third file should appear even while recording.
        with patch("app.ws.audio_persistence.SegmentAudioWriter") as factory:
            for _ in range(120):
                await self.recorder.append((b"ab", b"ab", bytes(2)), False)
            paths = await self.recorder.finish()
            factory.assert_not_called()
        self.assertEqual(b"ab" * 120, self.pcm(paths["audio_path"]))
        self.assertIsNone(paths["mic_audio_path"])
        self.assertIsNone(paths["system_audio_path"])
        self.assertEqual(1, len(list(self.root.rglob("*.wav"))))

    async def test_late_split_replays_mic_and_pads_system_across_chunk_boundary(self):
        block = b"ab" * 1600
        for _ in range(330):
            await self.recorder.append((block, block, bytes(len(block))), False)
        await self.recorder.append((b"12", b"34", b"56"), True)
        await self.recorder.append((b"78", b"78", bytes(2)), True)
        paths = await self.recorder.finish()
        self.assertEqual(block * 330 + b"1278", self.pcm(paths["audio_path"]))
        self.assertEqual(block * 330 + b"3478", self.pcm(paths["mic_audio_path"]))
        self.assertEqual(bytes(len(block) * 330) + b"56\0\0", self.pcm(paths["system_audio_path"]))

    async def test_slow_disk_bounds_backlog_and_finishes_in_order_off_loop(self):
        loop_thread = threading.get_ident()
        writing = threading.Event()
        allow_write = threading.Event()
        original = SegmentAudioWriter.append
        close = SegmentAudioWriter.close
        owners = set()

        def delayed(writer, pcm):
            owners.add(threading.get_ident())
            writing.set()
            if not allow_write.wait(5):
                raise TimeoutError("Blocked event loop")
            original(writer, pcm)

        def closing(writer):
            owners.add(threading.get_ident())
            return close(writer)

        with patch.object(SegmentAudioWriter, "append", delayed), patch.object(SegmentAudioWriter, "close", closing):
            try:
                for i in range(64):
                    await self.recorder.append((bytes([i, 0]), b"", b""), False)
                self.assertTrue(await asyncio.to_thread(writing.wait, 2))
                pending = asyncio.create_task(self.recorder.append((b"zz", b"", b""), False))
                await asyncio.sleep(0)
                self.assertFalse(pending.done())
            finally:
                allow_write.set()
            await pending
            paths = await self.recorder.finish()
        self.assertNotIn(loop_thread, owners)
        self.assertEqual(1, len(owners))
        self.assertEqual(b"".join(bytes([i, 0]) for i in range(64)) + b"zz", self.pcm(paths["audio_path"]))

    async def test_backfill_error_discards_partial_auxiliary_tracks_only(self):
        await self.recorder.append((b"ab", b"ab", bytes(2)), False)
        with patch.object(SegmentAudioWriter, "pcm_chunks", side_effect=OSError("disk")):
            with self.assertLogs("app.ws.audio_handler", level="WARNING"):
                await self.recorder.append((b"cd", b"ab", b"ef"), True)
                paths = await self.recorder.finish()
        self.assertEqual(b"abcd", self.pcm(paths["audio_path"]))
        self.assertIsNone(paths["mic_audio_path"])
        self.assertIsNone(paths["system_audio_path"])
