"""Shared audio utility functions."""

import io
import struct
from pathlib import Path
from math import ceil

import numpy as np


def make_wav_header(
    pcm_data: bytes,
    sample_rate: int = 16000,
    bits_per_sample: int = 16,
    channels: int = 1,
) -> bytes:
    """Create a minimal WAV header for raw PCM data."""
    data_size = len(pcm_data)
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8

    header = struct.pack(
        '<4sI4s4sIHHIIHH4sI',
        b'RIFF',
        36 + data_size,
        b'WAVE',
        b'fmt ',
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b'data',
        data_size,
    )
    return header


def pcm16_to_float32(pcm_bytes: bytes) -> np.ndarray:
    """Convert PCM16 bytes to float32 numpy array in [-1, 1]."""
    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    return samples.astype(np.float32) / 32768.0


def resolve_ffmpeg() -> str | None:
    """Locate ffmpeg: the desktop launcher's bundled copy wins over PATH."""
    import os
    import shutil

    override = os.environ.get("BACKCHANNEL_FFMPEG")
    if override and os.path.isfile(override):
        return override
    return shutil.which("ffmpeg")


def _decode_blocks(source, max_seconds: float | None) -> bytes:
    """Mix and resample one second at a time, independent of header duration."""
    sr = source.samplerate
    if not 1 <= source.channels <= 16 or not 1000 <= sr <= 384000:
        raise ValueError("Unsupported channel count or sample rate.")
    limit = int(max_seconds * 16000) + 1 if max_seconds is not None else None
    output = io.BytesIO()
    while limit is None or output.tell() < limit * 2:
        frames = sr
        if limit is not None:
            frames = min(sr, ceil((limit - output.tell() // 2) * sr / 16000))
        block = source.read(frames=frames, dtype="int16", always_2d=True)
        if not len(block):
            break
        mono = block.mean(axis=1).astype(np.int16) if source.channels > 1 else block[:, 0]
        if sr != 16000:
            count = int(len(mono) * 16000 / sr)
            indices = np.arange(count) * (sr / 16000)
            mono = np.interp(indices, np.arange(len(mono)), mono).astype(np.int16)
        output.write(mono.tobytes())
    return output.getvalue() if limit is None else output.getvalue()[:limit * 2]


def convert_to_pcm16(
    file_bytes: bytes | Path,
    source_format: str,
    *,
    max_seconds: float | None = None,
) -> bytes:
    """Decode in-memory audio or a staged file to PCM16 16 kHz mono."""
    import os
    import subprocess
    import tempfile

    # Try soundfile first (handles WAV, FLAC, OGG)
    try:
        import soundfile as sf
        with sf.SoundFile(file_bytes if isinstance(file_bytes, Path) else io.BytesIO(file_bytes)) as source:
            return _decode_blocks(source, max_seconds)
    except Exception:
        pass

    # Fallback to ffmpeg for formats like m4a, mp3, webm
    ffmpeg = resolve_ffmpeg()
    if ffmpeg is None:
        raise RuntimeError(
            f"FFmpeg is required to read {source_format} audio but was not "
            "found on this machine. Install FFmpeg and make sure it is on "
            "PATH, then restart Backchannel."
        )

    output_limit = int(max_seconds * 16000) + 1 if max_seconds is not None else None
    duration_args = ["-t", f"{output_limit / 16000:.8f}"] if output_limit is not None else []
    input_path = None
    try:
        input_arg = "pipe:0"
        run_options = {"input": file_bytes}
        normalized_format = source_format.lower().lstrip(".")
        if isinstance(file_bytes, Path):
            input_arg = str(file_bytes)
            run_options = {}
        elif normalized_format in {"m4a", "mp4", "mov"}:
            with tempfile.NamedTemporaryFile(
                suffix=f".{normalized_format}",
                delete=False,
            ) as temp_input:
                input_path = temp_input.name
                temp_input.write(file_bytes)
            input_arg = input_path
            run_options = {}

        result = subprocess.run(
            [
                ffmpeg, "-y", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                "-i", input_arg,
                *duration_args,
                "-ar", "16000", "-ac", "1", "-f", "s16le",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=60,
            **run_options,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"FFmpeg timed out while decoding {source_format} audio."
        ) from exc
    except subprocess.CalledProcessError as exc:
        lines = (exc.stderr or b"").decode(errors="replace").strip().splitlines()
        detail = lines[-1] if lines else "unknown ffmpeg error"
        if input_arg != "pipe:0":
            detail = detail.replace(input_arg, "temporary input")
        raise RuntimeError(
            f"FFmpeg could not decode this {source_format} audio: {detail}"
        ) from exc
    finally:
        if input_path:
            try:
                os.unlink(input_path)
            except FileNotFoundError:
                pass

    pcm_data = result.stdout[: output_limit * 2 if output_limit is not None else None]
    if not pcm_data:
        raise RuntimeError(
            f"FFmpeg produced no audio while decoding this {source_format} file."
        )
    return pcm_data


def synthetic_speech_clip(seconds: int = 8) -> bytes:
    """A deterministic speech-band test tone with enough energy to pass the ASR
    speech gate. It only exercises the model for a SPEED measurement - the audio
    is not real speech, so its transcript is meaningless and unused.

    Lives here, below both local_fit (the ASR benchmark) and the on-device
    captioner (its warm-up), so neither imports the other.
    """
    sr = 16000
    t = np.arange(int(seconds * sr), dtype=np.float32) / sr
    tone = (
        0.6 * np.sin(2 * np.pi * 180 * t)
        + 0.4 * np.sin(2 * np.pi * 650 * t)
        + 0.3 * np.sin(2 * np.pi * 1400 * t)
    )
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 3.0 * t)  # syllable-rate modulation
    signal = np.clip(tone * envelope * 0.4, -1.0, 1.0)
    return (signal * 32767).astype("<i2").tobytes()
