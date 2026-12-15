"""Exercise cold runtime probes, tabular files and prompt logging off the call loop."""

import asyncio
import io
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import UploadFile
from openpyxl import Workbook

from app import main
from app.routers import diagnostics, offerings, pii_shield, retranscribe
from app.services import diarization_diagnostics as probes, gemini_files, uploads
from app.services.pii import shield


class AsyncIOTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_diagnostics_share_one_cold_probe_off_loop(self):
        owner = threading.get_ident()
        started = threading.Event()
        release = threading.Event()
        missing = probes.probe_sortformer_environment(import_module=Mock(side_effect=ImportError()))

        def probe(*args):
            self.assertNotEqual(threading.get_ident(), owner)
            started.set()
            if not release.wait(4):
                raise AssertionError("event loop failed to advance during import")
            return missing

        runtime = SimpleNamespace(to_dict=lambda: {})
        with (
            patch.object(probes, "_host_environment", None),
            patch.object(probes, "_probe_host", side_effect=probe) as load,
            patch.object(diagnostics, "get_diarizer_runtime_config", AsyncMock(return_value=runtime)),
        ):
            tasks = [asyncio.create_task(diagnostics.get_diarization_diagnostics(None)) for _ in range(3)]
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
            finally:
                release.set()
            results = await asyncio.gather(*tasks)
            self.assertTrue(all(result["status"] == "unavailable" for result in results))
            extra = await asyncio.to_thread(probes.probe_sortformer_environment, model_id="another-model")
            self.assertEqual(extra.model_id, "another-model")
            load.assert_called_once()

    async def test_maintenance_and_egress_io_run_on_workers(self):
        owner = threading.get_ident()
        workers = []

        def work(*args):
            workers.append(threading.get_ident())
            return 0

        with (
            patch.object(main, "cleanup_orphan_track_audio", work),
            patch.object(pii_shield.egress, "recent", work),
            patch.object(pii_shield.egress, "clear", work),
            patch.object(shield, "get_settings_standalone", AsyncMock(return_value=shield.ShieldSettings())),
        ):
            await main._cleanup_orphan_audio(set())
            await pii_shield.outbound_prompts()
            await pii_shield.clear_outbound_prompts()
        self.assertEqual(3, len(workers))
        self.assertNotIn(owner, workers)

    async def test_benchmark_file_cleaned_when_worker_fails(self):
        paths = []

        def fail(path):
            paths.append(Path(path))
            self.assertEqual(paths[0].read_bytes()[:4], b"RIFF")
            raise RuntimeError("fixture")

        with patch.object(diagnostics, "benchmark_sortformer_audio", fail):
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                await asyncio.to_thread(diagnostics._benchmark_pcm, bytes(32000))
        self.assertFalse(paths[0].exists())

    async def test_workbook_and_csv_import_share_headers_and_close_input(self):
        wb = Workbook()
        wb.active.append(["Vendor", "Product Name"])
        wb.active.append(["Sound", "Example"])
        stream = io.BytesIO()
        wb.save(stream)
        expected = [{"vendor": "Sound", "product_name": "Example"}]
        self.assertEqual(await asyncio.to_thread(uploads.parse_table, stream.getvalue(), "data.xlsx"), expected)
        csv = b"vendor,product_name\nSound,Example\n"
        self.assertEqual(await asyncio.to_thread(uploads.parse_table, csv, "data.csv"), expected)
        owner = threading.get_ident()
        seen = []

        def stub(*args):
            seen.append(threading.get_ident())
            return []

        with patch.object(offerings, "parse_table", stub):
            await offerings.import_offerings(UploadFile(io.BytesIO(csv), filename="data.csv"), AsyncMock())
        self.assertEqual(1, len(seen))
        self.assertNotEqual(owner, seen[0])

    async def test_upload_uses_bounded_memory_stream_and_closes_on_error(self):
        streams = []

        async def upload(file, config):
            streams.append(file)
            self.assertEqual(file.read(), b"fictional text")
            self.assertEqual(config["mime_type"], "text/plain")
            raise RuntimeError("fixture")

        client = Mock()
        client.aio.files.upload = upload
        with (
            patch.object(gemini_files, "is_local_only", AsyncMock(return_value=False)),
            patch.object(shield, "is_enabled", AsyncMock(return_value=False)),
            patch.object(gemini_files, "resolve_provider_key", AsyncMock(return_value="dummy")),
            patch.object(gemini_files.genai, "Client", return_value=client),
        ):
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                await gemini_files.upload_and_summarize(b"fictional text", "story.txt", "text/plain")
            self.assertTrue(streams[0].closed)
            with patch.object(shield, "is_enabled", AsyncMock(return_value=True)):
                with self.assertRaisesRegex(ValueError, "PII Shield"):
                    await gemini_files.upload_and_summarize(b"fictional text", "story.txt", "text/plain")
            self.assertEqual(1, len(streams))

    def test_recording_reads_stay_inside_data_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "data"
            root.mkdir()
            (root / "segment.wav").write_bytes(b"ok")
            (root.parent / "other.wav").write_bytes(b"no")
            with patch.object(retranscribe, "data_dir", return_value=root):
                self.assertEqual(retranscribe._stored_audio_path("segment.wav"), root.resolve() / "segment.wav")
                self.assertIsNone(retranscribe._stored_audio_path("../other.wav"))
