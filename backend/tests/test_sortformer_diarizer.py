import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.services.sortformer_diarizer import SortformerDiarizer, extract_sortformer_turns
from app.services.speaker_diarizer import SpeakerRegistry
from app.services.voice_enrollment import LOCAL_VOICE_PROFILE_ID


def _embedding_from_signal_mean(pcm_float: np.ndarray, sample_rate: int) -> np.ndarray:
    del sample_rate
    if float(np.mean(pcm_float)) >= 0:
        return np.array([1.0, 0.0], dtype=np.float32)
    return np.array([0.0, 1.0], dtype=np.float32)


class StubSortformerDiarizer(SortformerDiarizer):
    def __init__(self, results, **kwargs):
        super().__init__(embedding_extractor=_embedding_from_signal_mean, **kwargs)
        self._results = list(results)

    def _run_sortformer(self, pcm_bytes: bytes):
        del pcm_bytes
        return self._results.pop(0)


class SharedSortformerTests(unittest.TestCase):
    def test_tracks_share_one_in_memory_model_and_keep_separate_labels(self):
        first = SortformerDiarizer(model_id="shared-test")
        second = SortformerDiarizer(model_id="shared-test")
        entered = threading.Event()
        release = threading.Event()
        calls = []

        class Model:
            def diarize(self, audio, sample_rate, batch_size):
                calls.append((float(audio[0]), sample_rate, batch_size))
                entered.set()
                release.wait(timeout=3)
                return []

        with (
            patch("app.services.sortformer_diarizer._load_sortformer_model", return_value=Model()) as load,
            patch("app.services.sortformer_diarizer._preferred_device", return_value="cpu"),
            patch("app.services.sortformer_diarizer.tempfile.TemporaryDirectory", side_effect=AssertionError),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            one = pool.submit(first._run_sortformer, b"\x00\x40")
            self.assertTrue(entered.wait(timeout=3))
            two = pool.submit(second._run_sortformer, b"\x00\xc0")
            try:
                self.assertFalse(first._model.lock.acquire(blocking=False))
                self.assertEqual(1, len(calls))
            finally:
                release.set()
            one.result()
            two.result()
            load.assert_called_once_with("shared-test")
            self.assertIs(first._model, second._model)
            self.assertEqual([(0.5, 16000, 1), (-0.5, 16000, 1)], calls)
            self.assertIsNot(first._speaker_map, second._speaker_map)
            self.assertIsNot(first._registry, second._registry)

    def test_legacy_input_is_removed_on_error_and_devices_are_separate(self):
        paths = []
        class Legacy:
            def diarize(self, audio, batch_size):
                path = Path(audio[0])
                paths.append(path)
                self_check = path.read_bytes()
                if self_check[:4] != b"RIFF":
                    raise AssertionError
                raise RuntimeError("legacy failure")

        with (
            patch("app.services.sortformer_diarizer._load_sortformer_model", side_effect=lambda _: Legacy()) as load,
            patch("app.services.sortformer_diarizer._preferred_device", side_effect=["cpu", "cuda"]),
        ):
            tracks = [SortformerDiarizer(model_id="device-test") for _ in range(2)]
            for track in tracks:
                with self.assertRaisesRegex(RuntimeError, "legacy failure"):
                    track._run_sortformer(b"\x00\x00")
            self.assertEqual(2, load.call_count)
            self.assertTrue(all(not p.exists() for p in paths))


class SortformerDiarizerTests(unittest.TestCase):
    def test_segments_record_absolute_start_across_windows(self):
        diarizer = StubSortformerDiarizer(
            [["0.00 1.00 speaker_0"], ["0.00 1.00 speaker_0"]],
            window_ms=1000,
        )
        diarizer._min_new_speaker_bytes = 0
        voice = (np.ones(16000, dtype=np.int16) * 1000).tobytes()

        first = diarizer.feed_audio(voice)
        second = diarizer.feed_audio(voice)

        self.assertEqual(0, first[0].start_sample)
        self.assertEqual(16000, second[0].start_sample)

    def test_first_short_turn_is_dropped_without_enrollment(self):
        diarizer = StubSortformerDiarizer([["0.00 1.00 speaker_0"]])
        voice = (np.ones(16000, dtype=np.int16) * 1000).tobytes()

        segments = diarizer._process_pcm_window(voice)

        self.assertEqual([], segments)
        self.assertEqual(0, diarizer._registry.profile_count)

    def test_profile_limit_emits_long_unmatched_turn_as_unknown(self):
        registry = SpeakerRegistry(threshold=0.95, max_profiles=1)
        registry.enroll("auto_1", np.array([1.0, 0.0], dtype=np.float32))
        diarizer = StubSortformerDiarizer(
            [["0.00 4.00 speaker_1"]],
            registry=registry,
        )
        voice = (np.ones(64000, dtype=np.int16) * -1000).tobytes()

        segments = diarizer._process_pcm_window(voice)

        self.assertEqual(["auto_unknown"], [segment.speaker_id for segment in segments])
        self.assertEqual(1, registry.profile_count)

    def test_first_short_turn_is_dropped_when_embedding_fails(self):
        def fail_embedding(pcm_float, sample_rate):
            del pcm_float, sample_rate
            raise RuntimeError("embedding unavailable")

        diarizer = StubSortformerDiarizer([["0.00 1.00 speaker_0"]])
        diarizer._embedding_extractor = fail_embedding
        voice = (np.ones(16000, dtype=np.int16) * 1000).tobytes()

        segments = diarizer._process_pcm_window(voice)

        self.assertEqual([], segments)
        self.assertEqual({}, diarizer._speaker_map)

    def test_enrollment_does_not_change_short_embedding_failure_behavior(self):
        registry = SpeakerRegistry(threshold=0.9)
        registry.enroll(
            LOCAL_VOICE_PROFILE_ID,
            np.array([1.0, 0.0], dtype=np.float32),
            fallback_for_unmatched=False,
        )

        def fail_embedding(pcm_float, sample_rate):
            del pcm_float, sample_rate
            raise RuntimeError("embedding unavailable")

        diarizer = StubSortformerDiarizer(
            [["0.00 1.00 speaker_0"]],
            registry=registry,
        )
        diarizer._embedding_extractor = fail_embedding
        voice = (np.ones(16000, dtype=np.int16) * 1000).tobytes()

        segments = diarizer._process_pcm_window(voice)

        self.assertEqual([], segments)
        self.assertEqual({}, diarizer._speaker_map)

    def test_extracts_turns_from_rttm_lines(self):
        result = [
            "SPEAKER sample 1 0.50 1.25 <NA> <NA> speaker_0 <NA> <NA>",
            "SPEAKER sample 1 2.00 0.75 <NA> <NA> speaker_1 <NA> <NA>",
        ]

        turns = extract_sortformer_turns(result)

        self.assertEqual(2, len(turns))
        self.assertEqual((0.5, 1.75, "speaker_0"), (turns[0].start_seconds, turns[0].end_seconds, turns[0].label))
        self.assertEqual((2.0, 2.75, "speaker_1"), (turns[1].start_seconds, turns[1].end_seconds, turns[1].label))

    def test_extracts_turns_from_simple_label_lines(self):
        result = ["0.00 1.00 speaker_a", "1.50 2.25 speaker_b"]

        turns = extract_sortformer_turns(result)

        self.assertEqual(
            [(0.0, 1.0, "speaker_a"), (1.5, 2.25, "speaker_b")],
            [(turn.start_seconds, turn.end_seconds, turn.label) for turn in turns],
        )

    def test_stitches_reused_sortformer_window_labels_by_voice_embedding(self):
        diarizer = StubSortformerDiarizer([
            ["0.00 4.00 speaker_0"],
            ["0.00 4.00 speaker_0"],
        ])
        first_voice = (np.ones(64000, dtype=np.int16) * 1000).tobytes()
        second_voice = (np.ones(64000, dtype=np.int16) * -1000).tobytes()

        first_segments = diarizer._process_pcm_window(first_voice)
        second_segments = diarizer._process_pcm_window(second_voice)

        self.assertEqual("auto_1", first_segments[0].speaker_id)
        self.assertEqual("auto_2", second_segments[0].speaker_id)


if __name__ == "__main__":
    unittest.main()
