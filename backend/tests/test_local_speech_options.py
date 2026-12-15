import hashlib
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from app.services import local_transcriber as local, nemotron_diarization as diar
from app.services.nemotron_asr import NemotronUnified
from app.services.pinned_speech import ARTIFACTS, FLUID, UNIFIED, ensure_files
from app.services.privacy import is_local_model
from app.services.transcription_language import model_languages
from app.services.transcription_runtime import is_supported_transcription_model
from scripts.compare_local_speech import edits, tokens


class SpeechOptionsTests(unittest.TestCase):
    def test_optional_models_are_local_and_skip_fit_until_downloaded(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(local, "data_dir", return_value=Path(directory)):
            for model in (FLUID, UNIFIED):
                self.assertTrue(is_local_model(model))
                self.assertTrue(is_supported_transcription_model(model))
                self.assertIn("de", model_languages(model))
                self.assertNotIn("ja", model_languages(model))
                self.assertFalse(local.available_for_fit(model))
            self.assertTrue(local.available_for_fit("local-whisper-base"))

    def test_pinned_download_repair_offline_reuse_and_checksum(self):
        artifact = {"repo": "owner/test", "revision": "abc", "files": {
            "file": (3, hashlib.sha256(b"abc").hexdigest()),
        }}
        with tempfile.TemporaryDirectory() as directory, patch.dict(ARTIFACTS, {"model": artifact}):
            root = Path(directory)
            target = root / "file"
            target.write_bytes(b"a")
            with patch("huggingface_hub.hf_hub_download", side_effect=lambda **kw: target.write_bytes(b"abc")) as hub:
                ensure_files("model", root)
                ensure_files("model", root)
                hub.assert_called_once_with(repo_id="owner/test", revision="abc", filename="file", local_dir=root)
                target.write_bytes(b"bad")
                with self.assertRaisesRegex(ValueError, "Checksum"):
                    ensure_files("model", root)

    def test_quiet_gate_requires_consecutive_speech_and_skips_silence(self):
        with patch("app.services.speaker_diarizer.VoiceActivityDetector") as detector:
            self.assertFalse(local._quiet_speech(bytes(32000)))
            detector.assert_not_called()
            detector.return_value.FRAME_SAMPLES = 512
            pcm = np.full(512 * 6, 45, np.int16).tobytes()
            detector.return_value.process_frame.side_effect = [1, 1, 0, 1, 1, 1]
            self.assertFalse(local._quiet_speech(pcm))
            detector.return_value.process_frame.side_effect = [0, 1, 1, 1, 1, 0]
            self.assertTrue(local._quiet_speech(pcm))

    def test_blank_advances_frame_and_decoder_state_resets(self):
        engine = NemotronUnified.__new__(NemotronUnified)
        engine._features = Mock(return_value=(None, None))
        engine._encoder = Mock()
        engine._encoder.run.return_value = [np.ones((1, 1024, 2)), [2]]
        engine._tokens = {1: "\u2581test"}
        engine._advance = Mock(return_value=(None, None, None))
        engine._joiner = Mock()
        scores = np.eye(1, 4096, 1)
        blank = np.eye(1, 4096, 4095)
        engine._joiner.run.side_effect = [[scores], [blank], [blank], [blank], [blank]]
        self.assertEqual(engine.recognize(np.zeros(16000)), "test")
        self.assertEqual(engine.recognize(np.zeros(16000)), "")
        self.assertEqual([call.args[0] for call in engine._advance.call_args_list], [4095, 1, 4095])

    def test_score_keeps_numbers_and_non_latin_text(self):
        self.assertEqual(edits(tokens("Budget 9", "ami"), tokens("budget 90", "ami")), 1)
        self.assertEqual(tokens("\u4f1a\u8b70", "ja_jp"), ["\u4f1a", "\u8b70"])


class NativeImportTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_import_retains_short_unattributed_speech(self):
        from app.routers import imports

        pcm = bytes(32000)
        segments = diar.split_turns("SPEAKER f 1 0 1 <NA> <NA> speaker_1", pcm)
        db = Mock(execute=AsyncMock(return_value=Mock()), commit=AsyncMock())
        db.execute.return_value.scalars.return_value.all.return_value = []
        config = Mock(language="auto", batch_model_id=FLUID)
        draft = imports.AudioDraft(Mock(), config)
        transcriber = Mock(transcribe_segment=AsyncMock(return_value="Yes, absolutely"))
        with (
            patch.object(imports.settings, "NEMOTRON_DIARIZATION_CLI", "helper"),
            patch.object(imports, "convert_to_pcm16", return_value=pcm),
            patch.object(imports, "_stage_wav", return_value=None),
            patch.object(imports, "diarize_import", return_value=segments) as native,
            patch.object(imports, "get_transcription_runtime_config", return_value=config),
            patch.object(imports, "create_transcriber", return_value=transcriber),
            patch.object(imports, "get_next_sequence", return_value=1),
            patch.object(imports.shield, "protect_text", return_value="Yes, absolutely"),
        ):
            sid = uuid.uuid4()
            count = await imports._transcribe_audio_diarized(b"file", "wav", sid, None, persist_audio=True, draft=draft)
            db.add.assert_not_called()
            await imports._persist_diarized_segments(draft.turns, sid, db)
        native.assert_called_once_with(pcm, "helper", None)
        self.assertEqual(count, 1)
        db.add.assert_called_once()
        entry = db.add.call_args.args[0]
        self.assertIsNone(entry.speaker_id)
        self.assertEqual(entry.text, "Yes, absolutely")
        db.commit.assert_not_awaited()

    def test_turns_are_time_sorted_nonoverlapping_and_bounded(self):
        pcm = bytes(32000 * 30)
        data = "\n".join([
            "SPEAKER file 1 20.0 40.0 <NA> <NA> speaker_2",
            "SPEAKER file 1 1.0 20.0 <NA> <NA> speaker_1",
            "SPEAKER file 1 1.5 0.6 <NA> <NA> speaker_3",
        ])
        pieces, confirmed = diar.split_turns(data, pcm)
        self.assertEqual(confirmed, {"auto_1", "auto_2"})
        self.assertEqual([p.start_sample // 16000 for p in pieces], [1, 11, 21])
        self.assertEqual([len(p.pcm_bytes) // 32000 for p in pieces], [10, 10, 9])

    def test_repeated_short_turns_and_invalid_output(self):
        turns = "\n".join(f"SPEAKER f 1 {i} 1 <NA> <NA> speaker_4" for i in (1, 3, 5, 7))
        pieces, established = diar.split_turns(turns, bytes(32000 * 10))
        self.assertEqual(len(pieces), 4)
        self.assertEqual(established, {"auto_1"})
        with self.assertRaises(ValueError):
            diar.split_turns("SPEAKER f 1 nan 2 <NA> <NA> speaker_1", bytes(32000))

    def test_relative_commands_rejected_before_download(self):
        with patch.object(diar, "_weights") as weights:
            with self.assertRaises(ValueError):
                diar.diarize_import(bytes(32000), "nemo-speech")
            weights.assert_not_called()

    def test_cancellation_stops_child_and_cleans_temporary_audio(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(diar, "_weights", return_value="model"), \
                patch.object(diar.subprocess, "Popen") as popen:
            exe = Path(folder) / "nemo-speech.exe"
            exe.touch()
            child = popen.return_value.__enter__.return_value
            child.poll.return_value = None
            with self.assertRaises(InterruptedError):
                diar.diarize_import(bytes(32000), str(exe), Mock(side_effect=[None, InterruptedError()]))
            child.kill.assert_called_once()
            child.wait.assert_called_once()
            self.assertFalse(Path(popen.call_args.args[0][2]).exists())
            self.assertNotIn("GEMINI_API_KEY", popen.call_args.kwargs["env"])
