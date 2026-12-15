"""Verify ONNX CUDA execution with the bundled model and synthetic features."""

import json
import tempfile
from pathlib import Path

import numpy as np
import onnxruntime as ort

CUDA = "CUDAExecutionProvider"
MODEL = Path(__file__).resolve().parents[1] / "models" / "voxceleb_resnet152_LM.onnx"


def main() -> None:
    if CUDA not in ort.get_available_providers():
        raise SystemExit("This ONNX Runtime build has no CUDA provider. Rebuild with the GPU overlay.")
    with tempfile.TemporaryDirectory() as scratch:
        options = ort.SessionOptions()
        options.enable_profiling = True
        options.profile_file_prefix = str(Path(scratch) / "gpu")
        session = ort.InferenceSession(str(MODEL), options, providers=[CUDA, "CPUExecutionProvider"])
        if CUDA not in session.get_providers():
            raise SystemExit("ONNX fell back to CPU. Check the driver and CUDA library diagnostics above.")
        features = np.random.default_rng(42).normal(size=(1, 199, 80)).astype(np.float32)
        output = session.run(None, {session.get_inputs()[0].name: features})[0]
        profile = json.loads(Path(session.end_profiling()).read_text(encoding="utf-8"))
        if output.shape != (1, 256) or not np.isfinite(output).all():
            raise SystemExit("Invalid test embedding.")
        kernels = sum(
            event.get("args", {}).get("provider") == CUDA
            and event["args"].get("op_name", "").endswith("Conv")
            for event in profile
        )
        if not kernels:
            raise SystemExit("No convolution ran on the GPU. Check the ONNX provider configuration.")
        print(f"ONNX Runtime {ort.__version__} ran {kernels} convolution operations on CUDA.")


if __name__ == "__main__":
    main()
