"""OpenAI Realtime transcription session — same surface as GeminiLiveSession.

Connects to the realtime WebSocket with intent=transcription, streams PCM16
audio (upsampled 16k -> 24k, which the API expects), and yields completed
input transcriptions as {"type": "transcript", "data": text} events.

Uses the GA event shapes: session.update with session.type="transcription"
(the pre-GA transcription_session.update event was removed). The buffer is
committed manually on a fixed cadence to finalize transcription items, which
the previous default (gpt-realtime-whisper) required because it rejected
server VAD. Kept for gpt-live-transcribe as well: manual commit works
regardless of whether a model also supports server VAD, so it stays until a
live run shows VAD-gated commits read better.
"""

import base64
import json
import logging

import numpy as np
import websockets

from app.services.batch_transcriber import _is_hallucination
from app.services.secrets import resolve_provider_key
from app.services.token_usage import record_token_usage
from app.services.transcription_language import language_code_or_none

logger = logging.getLogger(__name__)

REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
DEFAULT_TRANSCRIBE_MODEL = "gpt-live-transcribe"

# ponytail: fixed-cadence manual commit (~3s of 16 kHz source audio);
# upgrade to VAD-gated commits if transcripts read too choppy.
COMMIT_INTERVAL_BYTES = 3 * 32000

# Registry ids are the real API transcription model ids and pass through as-is.
TRANSCRIBE_MODEL_IDS = {
    "gpt-live-transcribe",
    "gpt-transcribe",
    "gpt-4o-transcribe",
    "gpt-4o-mini-transcribe",
}

# Ids that may persist in agent_configs rows from earlier registry versions.
# Stored selections are never rewritten in place (ALP-188), so a retired id has
# to keep resolving here or the agent fails at call time with "no longer
# exists" rather than at startup.
LEGACY_MODEL_ALIASES = {
    "openai-realtime": "gpt-4o-transcribe",
    "openai-realtime-mini": "gpt-4o-mini-transcribe",
    "openai-realtime-whisper": "gpt-live-transcribe",
    "gpt-realtime-whisper": "gpt-live-transcribe",
}


def resolve_transcribe_model(model_override: str | None) -> str:
    if model_override is None:
        return DEFAULT_TRANSCRIBE_MODEL
    if model_override in TRANSCRIBE_MODEL_IDS:
        return model_override
    return LEGACY_MODEL_ALIASES.get(model_override, model_override)


def _resample_16k_to_24k(pcm_bytes: bytes) -> bytes:
    if not pcm_bytes:
        return b""
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    n_out = len(samples) * 3 // 2
    x_out = np.linspace(0, len(samples) - 1, n_out)
    resampled = np.interp(x_out, np.arange(len(samples)), samples)
    return resampled.astype(np.int16).tobytes()


def _session_update_payload(model: str, language: str | None = None) -> dict:
    """GA transcription session config. turn_detection is omitted on purpose:
    the buffer is committed manually on a fixed cadence, which every supported
    transcription model accepts. `language` is an ISO 639-1 code, sent only
    when the workspace sets one; without it the model detects the language."""
    transcription = {"model": model}
    if language:
        if model in {"gpt-live-transcribe", "gpt-transcribe"}:
            transcription["languages"] = [language]
        else:
            transcription["language"] = language
    return {
        "type": "session.update",
        "session": {
            "type": "transcription",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "transcription": transcription,
                },
            },
        },
    }


def _parse_event(event: dict) -> str | None:
    """Return transcript text from a completed input transcription event, else None."""
    if event.get("type") != "conversation.item.input_audio_transcription.completed":
        return None
    text = (event.get("transcript") or "").strip()
    if not text:
        return None
    if _is_hallucination(text):
        logger.info("Filtered hallucinated realtime transcript (%d chars)", len(text))
        return None
    return text


class OpenAIRealtimeSession:
    def __init__(
        self,
        api_key: str | None = None,
        model_override: str | None = None,
        session_id=None,
        language: str | None = None,
    ):
        self._api_key = api_key
        self._ws = None
        self._transcribe_model = resolve_transcribe_model(model_override)
        self._language = language_code_or_none(language)
        self._bytes_since_commit = 0
        self.session = None  # parity with GeminiLiveSession's "connected" marker
        self._session_id = session_id

    async def connect(self):
        key = self._api_key or await resolve_provider_key("openai")
        if not key:
            raise RuntimeError("No API key configured for openai; add one in Admin -> Connections")
        self._ws = await websockets.connect(
            REALTIME_URL,
            additional_headers={"Authorization": f"Bearer {key}"},
            max_size=16 * 1024 * 1024,
        )
        await self._ws.send(json.dumps(
            _session_update_payload(self._transcribe_model, self._language)
        ))
        self._bytes_since_commit = 0
        self.session = self._ws
        logger.info(
            f"OpenAI Realtime transcription session connected ({self._transcribe_model})"
        )
        return self._ws

    async def send_audio(self, audio_data: bytes):
        if not self._ws:
            return
        await self._ws.send(json.dumps({
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(_resample_16k_to_24k(audio_data)).decode(),
        }))
        self._bytes_since_commit += len(audio_data)
        if self._bytes_since_commit >= COMMIT_INTERVAL_BYTES:
            self._bytes_since_commit = 0
            await self._ws.send(json.dumps({"type": "input_audio_buffer.commit"}))

    async def receive_responses(self):
        if not self._ws:
            return
        async for raw in self._ws:
            try:
                event = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if event.get("type") == "error":
                logger.warning(f"OpenAI Realtime error event: {event.get('error')}")
                continue
            if event.get("type") == "conversation.item.input_audio_transcription.completed":
                # Usage here is per completed item, not cumulative, so rows add
                # up. For gpt-live-transcribe it arrives as a duration payload
                # rather than token counts (ALP-300); record_token_usage stores
                # the seconds and the per-minute rate is applied at display.
                await record_token_usage(
                    self._session_id,
                    "audio_gateway",
                    self._transcribe_model,
                    event.get("usage"),
                )
            text = _parse_event(event)
            if text:
                yield {"type": "transcript", "data": text}

    async def close(self):
        if self._ws:
            try:
                await self._ws.close()
            except Exception as e:
                logger.warning(f"Error closing OpenAI Realtime session: {e}")
            self._ws = None
            self.session = None
            logger.info("OpenAI Realtime session closed")
