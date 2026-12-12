"""Optional file-only Nemotron 3 diarization via NVIDIA NeMo-Speech.cpp."""

import math
import os
import re
import subprocess
import tempfile
import threading
import time
import wave
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from app.services import model_downloads
from app.services.pinned_speech import DIARIZATION, ensure_files, is_ready
from app.services.secrets import data_dir
from app.services.speaker_diarizer import DiarizedSegment

_RATE = 16000
_MODEL = "Nemotron-3-Diarization.q8_0.gguf"
_MODEL_LOCK = threading.Lock()


def _weights() -> Path:
    root = data_dir() / "asr-models" / DIARIZATION
    with _MODEL_LOCK:
        if not is_ready(DIARIZATION, root) and model_downloads.claim(
            DIARIZATION, "Nemotron 3 Diarization", "Speaker separation"
        ):
            with model_downloads.download(DIARIZATION, "Nemotron 3 Diarization"):
                ensure_files(DIARIZATION, root)
        else:
            ensure_files(DIARIZATION, root)
    return (root / _MODEL).resolve()


def _intervals(rttm: str, length: int) -> list[tuple[int, int, str]]:
    """Map a single recording's RTTM rows to sample offsets and local speaker IDs."""
    turns = []
    for line in rttm.splitlines():
        fields = line.split()
        if not fields or fields[0] != "SPEAKER":
            continue
        if len(fields) < 8 or not re.fullmatch("speaker_[0-9]+", fields[7]):
            raise ValueError("Invalid Nemotron speaker output")
        start, duration = float(fields[3]), float(fields[4])
        if not math.isfinite(start + duration) or start < 0 or duration <= 0:
            raise ValueError("Invalid Nemotron speaker times")
        a = round(start * _RATE)
        b = min(length, round((start + duration) * _RATE))
        if b > a:
            turns.append((a, -b, fields[7]))

    # A mono waveform cannot separate simultaneous voices. Attribute each
    # sample once, giving the earlier speaker priority until their turn ends.
    merged = []
    for start, neg_end, speaker in sorted(turns):
        end = -neg_end
        if merged:
            prev, boundary, label = merged[-1]
            if end <= boundary:
                continue
            if speaker == label and start - boundary <= int(0.35 * _RATE):
                merged[-1] = prev, end, speaker
                continue
            start = max(start, boundary)
        merged.append((start, end, speaker))
    return merged


def split_turns(rttm: str, pcm: bytes) -> tuple[list[DiarizedSegment], set[str]]:
    segments = []
    totals = Counter()
    labels = {}
    for a, b, label in _intervals(rttm, len(pcm) // 2):
        if b - a < _RATE // 2:
            continue
        speaker = labels.setdefault(label, f"auto_{len(labels) + 1}")
        totals[speaker] += b - a
        # Evenly divide long turns to avoid losing a short tail to filtering.
        count = math.ceil((b - a) / (15 * _RATE))
        for index in range(count):
            start = a + (b - a) * index // count
            end = a + (b - a) * (index + 1) // count
            segments.append(DiarizedSegment(speaker, pcm[2 * start:2 * end], start))
    return segments, {key for key, samples in totals.items() if samples >= 4 * _RATE}


def _run(command, timeout, cancel_check):
    # Never pass application or provider credentials to the native helper.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG") if k in os.environ}
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if cancel_check:
                    cancel_check()
                if time.monotonic() >= deadline:
                    raise ValueError("Nemotron 3 speaker separation timed out.")
                time.sleep(0.2)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise ValueError("Nemotron 3 speaker separation failed. Check the configured NeMo-Speech.cpp installation.")


def diarize_import(pcm: bytes, executable: str, cancel_check: Callable[[], None] | None = None):
    cli = Path(executable)
    if not cli.is_absolute() or not cli.is_file() or cli.name.lower() not in {"nemo-speech", "nemo-speech.exe"}:
        raise ValueError("NEMOTRON_DIARIZATION_CLI must point to the installed nemo-speech executable.")
    if cancel_check:
        cancel_check()
    model = _weights()
    with tempfile.TemporaryDirectory(prefix="bc-diar-") as scratch:
        source, output = Path(scratch) / "input.wav", Path(scratch) / "turns.rttm"
        with wave.open(str(source), "wb") as wav:
            wav.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        _run([
            str(cli), "diarize", str(source), "--model", str(model), "--device", "cpu",
            "--preset", "v3-offline", "--format", "rttm", "--output", str(output),
        ], 120 + len(pcm) / _RATE, cancel_check)
        return split_turns(output.read_text(encoding="utf-8"), pcm)
