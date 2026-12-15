"""Provider API-key connection health.

A key counts as "connected" once that exact key (matched by fingerprint) has
passed a connection test. Keys that have never been tested are treated as
available so the UI does not lock working setups; a background task at
startup tests them and records the outcome, after which a bad key locks its
provider's models until it is replaced or passes a test.
"""

import asyncio
import logging

import httpx

from app.services.app_settings import get_app_setting, set_app_setting
from app.services.redaction import redact_text
from app.services.endpoint_network import EndpointError, endpoint_client, validate_base_url
from app.services.llm_endpoint import (
    auth_headers,
    fallback_base_url,
    normalize_base_url,
    resolve_base_url,
)
from app.services.secrets import (
    PROVIDERS,
    env_provider_key,
    get_provider_key,
    get_secret,
    key_fingerprint,
    mask_key,
)

logger = logging.getLogger(__name__)

_FAILED_PREFIX = "failed:"


def _status_key(provider: str) -> str:
    return f"credentials.{provider}.verified_fingerprint"


async def run_connection_test(provider: str, key: str, base_url: str = "") -> tuple[bool, str]:
    """Probe a provider. base_url defaults to the hosted OpenAI API, so the
    Google and OpenAI paths behave exactly as they did before it existed."""
    try:
        if provider == "google":
            from google import genai

            from app.services.provider_runtime import google_client

            async with google_client(genai.Client, key) as client:
                await client.aio.models.list(config={"page_size": 1})
        else:
            url = validate_base_url(normalize_base_url(base_url) or fallback_base_url())
            async with endpoint_client(url, timeout=15) as client:
                resp = await client.get(f"{url}/models", headers=auth_headers(key))
                resp.raise_for_status()
        return True, "Connection successful"
    except EndpointError as exc:
        return False, str(exc)
    except httpx.HTTPStatusError as exc:
        return False, f"Server returned HTTP {exc.response.status_code}"
    except Exception as e:
        # The message is shown in Admin and stored on the endpoint row, so it
        # is scrubbed here rather than trusting every SDK to omit the key.
        return False, redact_text(str(e))[:300]


async def record_test_outcome(db, provider: str, key: str, ok: bool) -> None:
    fingerprint = await asyncio.to_thread(key_fingerprint, key)
    value = fingerprint if ok else f"{_FAILED_PREFIX}{fingerprint}"
    await set_app_setting(db, _status_key(provider), value)
    await db.commit()


async def clear_test_outcome(db, provider: str) -> None:
    await set_app_setting(db, _status_key(provider), "")
    await db.commit()


async def _status_inputs(db, provider: str):
    stored = await get_secret(db, f"credentials.{provider}.api_key")
    effective = stored or env_provider_key(provider)
    record = await get_app_setting(db, _status_key(provider))
    return provider, stored, effective, record


async def _status(provider, stored, effective, record):
    fingerprint = await asyncio.to_thread(key_fingerprint, effective) if effective and record else ""
    connected = bool(fingerprint) and record == fingerprint
    known_bad = bool(fingerprint) and record == f"{_FAILED_PREFIX}{fingerprint}"
    return {
        "provider": provider,
        "configured": bool(stored),
        "env_fallback": bool(not stored and effective),
        "masked": mask_key(effective),
        "connected": connected,
        "key_available": bool(effective) and not known_bad,
    }


async def get_provider_status(db, provider: str) -> dict:
    return await _status(*await _status_inputs(db, provider))


async def provider_statuses(db) -> list[dict]:
    # Keep the shared SQLAlchemy session on one task. Only independent CPU
    # work is concurrent, with a maximum of one task per registered provider.
    inputs = [await _status_inputs(db, provider) for provider in PROVIDERS]
    return await asyncio.gather(*(_status(*row) for row in inputs))


async def provider_key_availability(db) -> dict[str, bool]:
    return {row["provider"]: row["key_available"] for row in await provider_statuses(db)}


async def verify_untested_provider_keys() -> None:
    """Test provider keys that have no recorded outcome for their current value."""
    from app.database import async_session

    from app.services.privacy import get_local_only

    try:
        async with async_session() as db:
            if await get_local_only(db):
                logger.info("Privacy First mode is on; skipping provider key verification")
                return
            for provider in PROVIDERS:
                key = await get_provider_key(db, provider)
                # Keyless providers (a local OpenAI-compatible server) are not
                # probed at startup; the Test button in Admin covers them.
                if not key:
                    continue
                record = await get_app_setting(db, _status_key(provider))
                fingerprint = await asyncio.to_thread(key_fingerprint, key)
                if record in (fingerprint, f"{_FAILED_PREFIX}{fingerprint}"):
                    continue
                base_url = await resolve_base_url(db, provider)
                ok, message = await run_connection_test(provider, key, base_url)
                await record_test_outcome(db, provider, key, ok)
                if ok:
                    logger.info(f"Verified {provider} API key connection at startup")
                else:
                    logger.warning(f"{provider} API key failed its connection test: {message}")
    except Exception:
        logger.exception("Startup provider key verification failed")
