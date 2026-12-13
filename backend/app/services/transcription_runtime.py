from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import MODEL_REGISTRY, current_model_id
from app.models import AgentConfig
from app.services.app_settings import get_app_setting, set_app_setting
from app.services.pii.state import shield_enabled
from app.services.privacy import DEFAULT_LOCAL_BATCH_MODEL, get_local_only, is_local_model
from app.services.transcription_language import (
    AUTO_LANGUAGE,
    SETTING_TRANSCRIPTION_LANGUAGE,
    is_supported_language,
    language_options,
    normalize_language,
)

SETTING_BATCH_TRANSCRIBER_MODEL = "transcription.batch.model_id"
AUDIO_GATEWAY_SLUG = "audio_gateway"
@dataclass(frozen=True)
class TranscriptionRuntimeConfig:
    batch_model_id: str
    live_preview_model_id: str
    description: str
    language: str = AUTO_LANGUAGE

    def to_dict(self) -> dict:
        return {
            "batch_model_id": self.batch_model_id,
            "live_preview_model_id": self.live_preview_model_id,
            "description": self.description,
            "language": self.language,
            "language_options": language_options(),
        }


def is_supported_transcription_model(model_id: str) -> bool:
    model = next((model for model in MODEL_REGISTRY if model["id"] == current_model_id(model_id)), None)
    return bool(model and model.get("supports_batch_audio"))


def is_supported_live_model(model_id: str) -> bool:
    model = next((model for model in MODEL_REGISTRY if model["id"] == current_model_id(model_id)), None)
    return bool(model and model.get("supports_live_audio"))


async def _get_audio_gateway_config(db: AsyncSession) -> AgentConfig | None:
    result = await db.execute(select(AgentConfig).where(AgentConfig.slug == AUDIO_GATEWAY_SLUG))
    return result.scalar_one_or_none()


async def audio_lock_reason(db: AsyncSession) -> str:
    """Why call audio may not leave this machine right now, or "".

    Two switches lock audio to local models. Privacy First locks everything.
    The PII Shield locks audio alone: text can be tokenized before a cloud
    model sees it, audio cannot, so with the shield on the batch transcriber
    and the live gateway must be local while text models stay free.
    """
    if await get_local_only(db):
        return "Privacy First mode is on"
    if await shield_enabled(db):
        return "The PII Shield is on"
    return ""


async def get_transcription_runtime_config(db: AsyncSession) -> TranscriptionRuntimeConfig:
    configured_model = await get_app_setting(
        db,
        SETTING_BATCH_TRANSCRIBER_MODEL,
        "",
    )
    configured_model = current_model_id(configured_model)
    if (
        is_supported_transcription_model(configured_model)
        and not is_local_model(configured_model)
        and await audio_lock_reason(db)
    ):
        # Privacy First or the PII Shield: never send audio to a cloud transcriber.
        configured_model = DEFAULT_LOCAL_BATCH_MODEL

    # The live preview model is the Audio Gateway agent's model; keep the two
    # views (this card and the agent list) reading and writing the same row.
    gateway = await _get_audio_gateway_config(db)
    live_model = gateway.model_id if gateway else ""

    return TranscriptionRuntimeConfig(
        batch_model_id=configured_model,
        live_preview_model_id=live_model,
        description=(
            "Batch transcription creates finalized transcript text for audio imports "
            "and diarized live segments. Live preview transcription is the separate "
            "audio gateway agent used only for interim captions while a call is active."
        ),
        language=normalize_language(
            await get_app_setting(db, SETTING_TRANSCRIPTION_LANGUAGE, AUTO_LANGUAGE)
        ),
    )


async def set_transcription_language(db: AsyncSession, language: str) -> TranscriptionRuntimeConfig:
    code = (language or "").strip().lower() or AUTO_LANGUAGE
    if not is_supported_language(code):
        raise ValueError(f"Unsupported transcription language: {language!r}.")
    await set_app_setting(db, SETTING_TRANSCRIPTION_LANGUAGE, code)
    await db.commit()
    return await get_transcription_runtime_config(db)


async def set_batch_transcriber_model(db: AsyncSession, model_id: str) -> TranscriptionRuntimeConfig:
    if model_id and not is_supported_transcription_model(model_id):
        raise ValueError("Selected model is not available for batch audio transcription.")
    if model_id and not is_local_model(model_id):
        reason = await audio_lock_reason(db)
        if reason:
            raise ValueError(f"{reason}: only local transcription models can be selected.")
    await set_app_setting(db, SETTING_BATCH_TRANSCRIBER_MODEL, model_id)
    await db.commit()
    return await get_transcription_runtime_config(db)


async def set_live_preview_model(db: AsyncSession, model_id: str) -> TranscriptionRuntimeConfig:
    if model_id and not is_supported_live_model(model_id):
        raise ValueError("Selected model is not available for live interim transcription.")
    if model_id and not is_local_model(model_id):
        reason = await audio_lock_reason(db)
        if reason:
            raise ValueError(
                f"{reason}: the cloud live audio gateway is disabled and only "
                "local models can be selected."
            )
    gateway = await _get_audio_gateway_config(db)
    if gateway is None:
        raise ValueError("Audio gateway agent is not configured.")
    gateway.model_id = model_id
    await db.commit()
    return await get_transcription_runtime_config(db)
