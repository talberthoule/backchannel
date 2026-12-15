import re

from app.config import settings

_MIN_NEW_SPEAKER_SECONDS = settings.MIN_NEW_SPEAKER_MS / 1000.0
_MIN_NEW_SPEAKER_WORDS = 10


def should_defer_new_speaker_segment(
    pcm_bytes: bytes,
    text: str,
    sample_rate: int = 16000,
) -> bool:
    """Delay one-off short fragments from creating durable speaker rows."""
    return defer_short_turn(len(pcm_bytes), text, sample_rate)


def defer_short_turn(byte_count: int, text: str, sample_rate: int = 16000) -> bool:
    duration_seconds = byte_count / float(sample_rate * 2)
    word_count = len(re.findall(r"[A-Za-z0-9']+", text))
    return duration_seconds < _MIN_NEW_SPEAKER_SECONDS or word_count < _MIN_NEW_SPEAKER_WORDS
