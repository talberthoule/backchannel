import gc
import sys
import weakref
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.services import local_transcriber


class LocalModelCacheTests(unittest.TestCase):
    def tearDown(self):
        local_transcriber._loaded.clear()

    def test_prepares_cache_path_without_touching_populated_caches(self):
        # v3 loads int8 (about 0.65 GB) rather than fp32 (2.4 GB); ALP-405.
        models = (
            ("local-whisper-base", "whisper-base", None),
            ("local-whisper-large-v3-turbo", "onnx-community/whisper-large-v3-turbo", "uint8"),
            ("local-parakeet-tdt-0.6b", "nemo-parakeet-tdt-0.6b-v2", None),
            ("local-parakeet-tdt-0.6b-v3", "nemo-parakeet-tdt-0.6b-v3", "int8"),
        )

        for model_id, name, quantization in models:
            for state in ("absent", "empty", "populated"):
                with self.subTest(model_id=model_id, state=state), tempfile.TemporaryDirectory() as tmp:
                    local_transcriber._loaded.clear()
                    root = Path(tmp)
                    path = root / "asr-models" / name
                    marker = path / ".partial"

                    if state != "absent":
                        path.mkdir(parents=True)
                    if state == "populated":
                        marker.write_text("keep", encoding="utf-8")

                    sentinel = object()

                    def fake_load_model(actual_name, actual_path, **_kwargs):
                        self.assertEqual(name, actual_name)
                        self.assertEqual(path, actual_path)
                        self.assertTrue(path.parent.is_dir())
                        self.assertEqual(state == "populated", path.exists())
                        if state == "populated":
                            self.assertEqual("keep", marker.read_text(encoding="utf-8"))
                        return sentinel

                    fake_onnx_asr = SimpleNamespace(
                        load_model=Mock(side_effect=fake_load_model)
                    )
                    with (
                        patch.object(local_transcriber, "data_dir", return_value=root),
                        patch.dict(sys.modules, {"onnx_asr": fake_onnx_asr}),
                    ):
                        self.assertIs(sentinel, local_transcriber._load_model(model_id))

                    fake_onnx_asr.load_model.assert_called_once()
                    args, kwargs = fake_onnx_asr.load_model.call_args
                    self.assertEqual((name, path), args)
                    self.assertEqual(quantization, kwargs["quantization"])
                    options = kwargs["sess_options"]
                    self.assertEqual(local_transcriber.settings.PARAKEET_V3_ONNX_THREADS,
                                     options.intra_op_num_threads)
                    self.assertEqual(1, options.inter_op_num_threads)
                    for pool in ("intra_op", "inter_op"):
                        self.assertEqual("0", options.get_session_config_entry(f"session.{pool}.allow_spinning"))

    def test_cache_reuses_hot_model_and_eviction_leaves_active_calls_intact(self):
        a, b, c = list(local_transcriber.LOCAL_MODEL_MAP)[:3]
        with patch.object(local_transcriber, "_create_model", side_effect=lambda _: Mock()) as create:
            hot = local_transcriber._load_model(a)
            pending = local_transcriber._load_model(b)
            self.assertIs(hot, local_transcriber._load_model(a))
            local_transcriber._load_model(c)
            self.assertEqual([a, c], list(local_transcriber._loaded))
            pending.recognize()
            self.assertEqual(3, create.call_count)


class BenchmarkCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_fit_releases_cold_models_and_preserves_warm_order(self):
        from app.services.local_fit import run_asr_fit
        from app.services.audio_utils import synthetic_speech_clip

        warm, other, cold = list(local_transcriber.LOCAL_MODEL_MAP)[:3]
        shared = Mock()
        shared.recognize.return_value = "shared test"
        refs = []
        def create(name):
            self.assertEqual(cold, name)
            model = Mock()
            model.recognize.return_value = "cold test"
            refs.append(weakref.ref(model))
            return model

        with (
            patch.dict(local_transcriber._loaded, {warm: shared, other: object()}, clear=True),
            patch("app.services.local_fit.available_for_fit", side_effect=lambda m: m in (warm, cold)),
            patch.object(local_transcriber, "_create_model", side_effect=create),
        ):
            result = await run_asr_fit(synthetic_speech_clip(5))
            self.assertEqual(["ok", "ok"], [m["status"] for m in result["asr_models"]])
            self.assertEqual(3, shared.recognize.call_count)
            self.assertEqual([warm, other], list(local_transcriber._loaded))
            self.assertEqual(1, len(refs))
            gc.collect()
            self.assertIsNone(refs[0]())


if __name__ == "__main__":
    unittest.main()
