import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.services.audio_store import SegmentAudioWriter
from app.services.diarizer_selection import flush_diarizer_segments
from app.services.ordered_transcription import OrderedTranscriptionQueue
from app.services.secrets import data_dir

logger = logging.getLogger("app.ws.audio_handler")


async def _flush_remaining_audio(
    diarizer: Any,
    transcription_queue: OrderedTranscriptionQueue,
    speaker_prefix: str = "",
) -> None:
    for segment in await asyncio.to_thread(flush_diarizer_segments, diarizer):
        try:
            transcription_queue.add(
                f"{speaker_prefix}{segment.speaker_id}",
                segment.pcm_bytes,
            )
        except Exception:
            pass


def _close_audio_writers(
    audio_writers: dict[str, SegmentAudioWriter | None],
    split_track_established: bool,
) -> dict[str, str | None]:
    paths: dict[str, str | None] = {}
    for track, writer in audio_writers.items():
        try:
            paths[track] = writer.close() if writer else None
        except Exception as exc:
            logger.warning("Failed to finalize %s segment audio: %s", track, type(exc).__name__)
            paths[track] = None
    if not split_track_established:
        for path in (paths["mic"], paths["system"]):
            if path:
                (data_dir() / path).unlink(missing_ok=True)
        paths["mic"] = paths["system"] = None
    return {
        "audio_path": paths["mixed"],
        "mic_audio_path": paths["mic"],
        "system_audio_path": paths["system"],
    }


def _append_audio_frames(
    audio_writers: dict[str, SegmentAudioWriter | None],
    frames: tuple[bytes, bytes, bytes],
    split_track_established: bool = True,
) -> None:
    for track, pcm in zip(("mixed", "mic", "system"), frames):
        if not split_track_established and track != "mixed":
            continue
        writer = audio_writers[track]
        if not writer:
            continue
        try:
            writer.append(pcm)
        except Exception as exc:
            logger.warning("Disabling %s segment audio persistence: %s", track, type(exc).__name__)
            _discard_writer(writer)
            audio_writers[track] = None


def _discard_writer(writer: SegmentAudioWriter) -> None:
    try:
        failed_path = writer.close()
        if isinstance(failed_path, str):
            (data_dir() / failed_path).unlink(missing_ok=True)
    except Exception:
        pass


class SegmentRecorder:
    """One ordered disk worker per call. Bound outstanding frames without dropping audio."""

    def __init__(self, session_id: uuid.UUID, number: int):
        self._session_id = session_id
        self._number = number
        self._writers = {
            "mixed": SegmentAudioWriter(session_id, number),
            "mic": None,
            "system": None,
        }
        self._split = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="call-wav")
        self._slots = asyncio.Semaphore(64)
        self._closed = False

    def _enable_split(self) -> None:
        # Before a share starts, mixed == mic. Replay the prefix from disk in
        # chunks to preserve the sample offsets without holding the call in RAM.
        self._split = True
        mixed = self._writers["mixed"]
        if mixed is None:
            return  # A failed mixed file cannot provide an aligned prefix.
        try:
            self._writers["mic"] = SegmentAudioWriter(self._session_id, self._number, track="mic")
            self._writers["system"] = SegmentAudioWriter(self._session_id, self._number, track="sys")
            for chunk in mixed.pcm_chunks():
                self._writers["mic"].append(chunk)
                self._writers["system"].append(bytes(len(chunk)))
        except Exception as exc:
            logger.warning("Cannot align auxiliary call audio (%s)", type(exc).__name__)
            for track in ("mic", "system"):
                writer, self._writers[track] = self._writers[track], None
                if writer is not None:
                    _discard_writer(writer)

    def _write(self, frames: tuple[bytes, bytes, bytes], split: bool) -> None:
        if split and not self._split:
            self._enable_split()
        _append_audio_frames(self._writers, frames, self._split)

    def _written(self, future: asyncio.Future) -> None:
        self._slots.release()
        if not future.cancelled() and (error := future.exception()) is not None:
            logger.warning("Could not persist audio frame (%s)", type(error).__name__)

    async def append(self, frames: tuple[bytes, bytes, bytes], split: bool) -> None:
        await self._slots.acquire()
        try:
            if self._closed:
                raise RuntimeError("Recording already closed")
            future = asyncio.get_running_loop().run_in_executor(self._executor, self._write, frames, split)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(self._written)

    def _close(self) -> dict[str, str | None]:
        return _close_audio_writers(self._writers, self._split)

    def finish(self) -> asyncio.Future[dict[str, str | None]]:
        """Queue close behind all accepted frames, even if the socket is cancelled."""
        self._closed = True
        try:
            return asyncio.get_running_loop().run_in_executor(self._executor, self._close)
        finally:
            self._executor.shutdown(wait=False)
