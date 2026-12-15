"""The GPU smoke must fail even when ONNX silently returns a valid CPU result."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from scripts import check_onnx_gpu as check


class GpuCheckTests(unittest.TestCase):
    def run_probe(self, *, fallback=False, kernel="Conv", provider=check.CUDA):
        def make_session(model, options, providers):
            profile = Path(options.profile_file_prefix + ".json")
            profile.write_text(json.dumps([
                {"name": "setup"},
                {"args": {"provider": provider, "op_name": kernel}},
            ]), encoding="utf8")
            session = Mock()
            session.get_providers.return_value = ["CPUExecutionProvider"] if fallback else providers
            session.get_inputs.return_value = [Mock()]
            session.run.return_value = [np.zeros((1, 256))]
            session.end_profiling.return_value = str(profile)
            return session

        with patch.object(check.ort, "get_available_providers", return_value=[check.CUDA]), \
             patch.object(check.ort, "InferenceSession", side_effect=make_session), \
             redirect_stdout(io.StringIO()) as out:
            check.main()
        return out.getvalue()

    def test_provider_present_but_library_load_failed(self):
        with self.assertRaisesRegex(SystemExit, "fell back"):
            self.run_probe(fallback=True)

    def test_provider_registration_alone_is_insufficient(self):
        with self.assertRaisesRegex(SystemExit, "No convolution"):
            self.run_probe(provider="CPUExecutionProvider")
        with self.assertRaisesRegex(SystemExit, "No convolution"):
            self.run_probe(kernel="MemcpyFromHost")

    def test_cuda_kernel_succeeded(self):
        self.assertIn("ran 1 convolution", self.run_probe(kernel="FusedConv"))
