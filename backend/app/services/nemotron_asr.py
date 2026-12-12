"""Greedy offline RNN-T inference for the pinned Unified ASR ONNX export."""

from pathlib import Path

import numpy as np


class NemotronUnified:
    """The export fixes the language prompt to auto and accepts 16 kHz mono."""

    BLANK = 4095
    MAX_SYMBOLS_PER_FRAME = 10

    def __init__(self, root: Path, session_options):
        import onnxruntime as ort
        from onnx_asr.preprocessors.numpy_preprocessor import NemoPreprocessorNumpy

        self._features = NemoPreprocessorNumpy("nemo128")

        def session(name):
            return ort.InferenceSession(
                str(root / f"{name}.onnx"), sess_options=session_options, providers=["CPUExecutionProvider"]
            )

        self._encoder = session("encoder")
        self._decoder = session("decoder")
        self._joiner = session("joiner")
        self._tokens = {}
        for line in (root / "tokens.txt").read_text(encoding="utf-8").splitlines():
            piece, index = line.rsplit(" ", 1)
            self._tokens[int(index)] = piece

    def _advance(self, symbol, hidden, cell):
        output, _, hidden, cell = self._decoder.run(None, {
            "targets": np.array([[symbol]], dtype=np.int32),
            "target_length": np.ones(1, dtype=np.int32),
            "states.1": hidden,
            "onnx::Slice_3": cell,
        })
        return output, hidden, cell

    def recognize(self, waveform: np.ndarray) -> str:
        features, length = self._features(waveform[None], np.array([len(waveform)], dtype=np.int64))
        encoded, frames = self._encoder.run(None, {"audio_signal": features, "length": length})
        # Decoder state is local to this utterance. Concurrent tracks share only
        # immutable vocabulary, feature tables and ORT sessions.
        initial = np.zeros((2, 1, 640), dtype=np.float32)
        prediction, hidden, cell = self._advance(self.BLANK, initial, initial)
        pieces = []
        for frame in range(int(frames[0])):
            vector = encoded[:, :, frame:frame + 1]
            for _ in range(self.MAX_SYMBOLS_PER_FRAME):
                scores = self._joiner.run(None, {"encoder_outputs": vector, "decoder_outputs": prediction})[0]
                symbol = int(np.argmax(scores))
                if symbol == self.BLANK:
                    break
                pieces.append(self._tokens[symbol])
                prediction, hidden, cell = self._advance(symbol, hidden, cell)
        return "".join(pieces).replace("\u2581", " ").strip()
