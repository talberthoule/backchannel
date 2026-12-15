"""CRUD and reachability checks for self-hosted OpenAI-compatible endpoints.

Every model listed on a saved endpoint becomes a selectable entry in
GET /api/models, so this router is what turns "I run a model on my own box"
into a named choice in the agent, chat, and analysis pickers.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.provider_runtime import invalidate as invalidate_provider_cache
from app.database import get_db
from app.services.custom_endpoints import (
    EndpointError,
    create_endpoint,
    delete_endpoint,
    get_endpoint,
    is_on_prem,
    list_endpoints,
    probe,
    record_probe,
    to_dict,
    update_endpoint,
)
from app.services.endpoint_network import validate_base_url
from app.services.privacy_state import get_local_only
from app.services.redaction import redact_text
from app.services.secrets import MasterKeyUnavailable, decrypt_value, master_key_recovery_message

router = APIRouter(prefix="/api/endpoints", tags=["endpoints"])


class EndpointModelIn(BaseModel):
    id: str
    label: str = ""


class EndpointIn(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    models: list[EndpointModelIn] = []
    enabled: bool = True


class EndpointPatch(BaseModel):
    # Omitted fields keep their stored value; an empty api_key clears the key.
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: list[EndpointModelIn] | None = None
    enabled: bool | None = None
    confirm_off_prem: bool = False


class ProbeIn(BaseModel):
    """Reachability check for an endpoint that has not been saved yet."""

    base_url: str
    api_key: str = ""


def _models_payload(models: list[EndpointModelIn] | None) -> list[dict] | None:
    if models is None:
        return None
    return [m.model_dump() for m in models]


async def _require(db: AsyncSession, endpoint_id: str):
    endpoint = await get_endpoint(db, endpoint_id)
    if endpoint is None:
        raise HTTPException(status_code=404, detail=f"Unknown endpoint: {endpoint_id}")
    return endpoint


@router.get("")
async def list_all(db: AsyncSession = Depends(get_db)):
    return [to_dict(endpoint) for endpoint in await list_endpoints(db)]


@router.post("", status_code=201)
async def add(body: EndpointIn, db: AsyncSession = Depends(get_db)):
    try:
        endpoint = await create_endpoint(
            db,
            name=body.name,
            base_url=body.base_url,
            api_key=body.api_key,
            models=_models_payload(body.models),
            enabled=body.enabled,
        )
    except EndpointError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MasterKeyUnavailable as exc:
        raise HTTPException(status_code=503, detail=master_key_recovery_message(exc)) from exc
    await db.commit()
    await invalidate_provider_cache()
    await db.refresh(endpoint)
    return to_dict(endpoint)


@router.put("/{endpoint_id}")
async def edit(endpoint_id: str, body: EndpointPatch, db: AsyncSession = Depends(get_db)):
    endpoint = await _require(db, endpoint_id)
    try:
        await update_endpoint(
            db,
            endpoint,
            name=body.name,
            base_url=body.base_url,
            api_key=body.api_key,
            models=_models_payload(body.models),
            enabled=body.enabled,
            confirm_off_prem=body.confirm_off_prem,
        )
    except EndpointError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MasterKeyUnavailable as exc:
        raise HTTPException(status_code=503, detail=master_key_recovery_message(exc)) from exc
    await db.commit()
    await invalidate_provider_cache()
    await db.refresh(endpoint)
    return to_dict(endpoint)


@router.delete("/{endpoint_id}", status_code=204)
async def remove(endpoint_id: str, db: AsyncSession = Depends(get_db)):
    """Delete an endpoint. Agents still pointing at one of its models keep the
    stored id and report the endpoint as missing until they are repointed."""
    endpoint = await _require(db, endpoint_id)
    await delete_endpoint(db, endpoint)
    await db.commit()
    await invalidate_provider_cache()


async def _check_probe(db: AsyncSession, url: str) -> None:
    local_only = await get_local_only(db)
    try:
        validate_base_url(url, local_only=local_only)
    except EndpointError as exc:
        raise HTTPException(status_code=409 if local_only else 400, detail=str(exc)) from exc


@router.post("/{endpoint_id}/test")
async def test(endpoint_id: str, db: AsyncSession = Depends(get_db)):
    """Probe a saved endpoint and record the outcome for its status badge."""
    endpoint = await _require(db, endpoint_id)
    await _check_probe(db, endpoint.base_url)
    ok, message, served = await probe(endpoint.base_url, decrypt_value(endpoint.api_key))
    # probe() already scrubs its messages; scrubbing again here means a
    # future message source cannot reintroduce the key into this response.
    message = redact_text(message)
    await record_probe(db, endpoint, ok, message)
    await db.commit()
    await db.refresh(endpoint)
    return {"ok": ok, "message": message, "served_models": served, "endpoint": to_dict(endpoint)}


@router.post("/probe")
async def probe_unsaved(body: ProbeIn, db: AsyncSession = Depends(get_db)):
    """Check a base URL before it is saved, and list what it serves.

    This is what lets the add form fill in the model list from the server
    instead of asking the user to type wire names by hand.
    """
    await _check_probe(db, body.base_url)
    ok, message, served = await probe(body.base_url, body.api_key.strip())
    return {
        "ok": ok,
        "message": redact_text(message),
        "served_models": served,
        "on_prem": is_on_prem(body.base_url),
    }
