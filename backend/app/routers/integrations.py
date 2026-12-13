"""Stable local reads. This namespace must never enter the UI reveal middleware."""
from __future__ import annotations

import ipaddress
import os
import re
from typing import Annotated, Literal
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import (
    Directive, Document, PiiRevealEvent, Question, Session, SessionSynthesis, Speaker,
    TokenUsage, TranscriptEntry,
)
from app.services.integration_grants import Grant, authenticate
from app.services.pii import shield, vault

router = APIRouter(prefix="/api/integrations/v1", tags=["Local integrations v1"])
bearer = HTTPBearer(auto_error=False, scheme_name="Local integration grant")
Resource = Literal["transcript", "insights", "speakers", "directives", "documents",
                   "signals", "usage", "briefings"]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=2147483647)]
SESSION_FIELDS = "id name meeting_type state created_at started_at ended_at"
# Select public fields explicitly. No ORM relationships, raw text, file URIs,
# display-name overrides, error strings, configuration or provider credentials.
READS = {
    "transcript": (TranscriptEntry, "sequence", "sequence timestamp speaker_id text"),
    "insights": (Question, "created_at",
                 "created_at item_type lens_label starred dismissed question rationale speaker_id "
                 "answered answer_summary needs_followup followup_question"),
    "speakers": (Speaker, "created_at", "name role is_user speaker_type"),
    "directives": (Directive, "created_at", "created_at text active"),
    "documents": (Document, "uploaded_at", "uploaded_at mime_type summary"),
    "signals": (SessionSynthesis, "created_at", "created_at mode status strategic_signals signal_history"),
    "usage": (TokenUsage, "created_at",
              "created_at source model_id input_tokens cached_input_tokens output_tokens thinking_tokens "
              "audio_input_tokens audio_output_tokens total_tokens audio_seconds"),
    "briefings": (SessionSynthesis, "created_at",
                  "created_at updated_at status top_outcomes client_objectives top_opportunities "
                  "risks_blockers action_plan unresolved_discovery_questions"),
}


def _local(request: Request) -> bool:
    headers = request.headers
    if any(name in headers for name in ("origin", "x-real-ip", "x-forwarded-for", "forwarded", "sec-fetch-site")):
        return False
    host = headers.getlist("host")
    if len(host) != 1 or not re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?", host[0]):
        return False
    try:
        peer = ipaddress.ip_address(request.client.host) if request.client else None
    except ValueError:
        return False
    return bool(peer and (peer.is_loopback or (
        os.getenv("BACKCHANNEL_INTEGRATION_BRIDGE") == "1" and peer.is_private
    )))


async def access(
    request: Request,
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    x_backchannel_reveal: Annotated[str | None, Header()] = None,
) -> tuple[Grant, bool]:
    if not _local(request):
        raise HTTPException(403, "Direct loopback requests only")
    grant = authenticate(auth.credentials) if auth and len(request.headers.getlist("authorization")) == 1 else None
    if grant is None:
        raise HTTPException(401, "Missing or invalid grant", headers={"WWW-Authenticate": "Bearer"})
    if x_backchannel_reveal is not None:
        if request.headers.getlist("x-backchannel-reveal") != ["on-device"] or not grant.reveal:
            raise HTTPException(403, "On-device reveal not authorized")
    return grant, x_backchannel_reveal is not None


Access = Annotated[tuple[Grant, bool], Depends(access)]
Database = Annotated[AsyncSession, Depends(get_db)]


def _fields(model, names):
    return [getattr(model, name) for name in names.split()]


def _resource_query(resource: Resource, session_id: UUID):
    model, order, fields = READS[resource]
    columns = [model.id, model.session_id, *_fields(model, fields)]
    if resource == "speakers":
        count = select(func.count(TranscriptEntry.id)).where(
            TranscriptEntry.session_id == session_id, TranscriptEntry.speaker_id == Speaker.id,
        ).scalar_subquery()
        columns.append(count.label("transcript_entries"))
    stmt = select(*columns).where(model.session_id == session_id)
    if resource == "briefings":
        stmt = stmt.where(SessionSynthesis.mode == "post_call")
    return stmt.order_by(getattr(model, order), model.id)


async def _audited(db, grant: Grant, resource: str, groups: dict[UUID, list]) -> None:
    # The UI's best-effort audit is inappropriate for an external reader.
    # Commit every session's event before letting any part of the page out.
    try:
        for sid, rows in groups.items():
            mapping = await vault.reveal_map(db, sid)
            rows[:], count = shield.substitute_payload(rows, mapping)
            db.add(PiiRevealEvent(session_id=sid, route=f"integration/v1/{grant.id}/{resource}",
                                  token_count=count))
        await db.commit()
    except Exception:
        await db.rollback()
        raise HTTPException(503, "Audited reveal unavailable") from None


async def _page(db, permission, resource, stmt, limit, offset, sid=None):
    grant, reveal = permission
    result = (await db.execute(stmt.limit(limit + 1).offset(offset))).mappings().all()
    rows = [dict(row) for row in result[:limit]]
    if reveal:
        groups = {sid: rows} if sid else {row["id"]: [row] for row in rows}
        await _audited(db, grant, resource, groups)
        if not sid:
            rows = [group[0] for group in groups.values()]
    return JSONResponse(jsonable_encoder({
        "version": 1, "resource": resource, "mode": "revealed" if reveal else "stored",
        "items": rows, "next_offset": offset + limit if len(result) > limit else None,
    }), headers={"Cache-Control": "no-store", "Vary": "Authorization, X-Backchannel-Reveal, X-Backchannel-Search"})


@router.get("/sessions")
async def sessions(
    permission: Access, db: Database, limit: Limit = 25, offset: Offset = 0,
    x_backchannel_search: Annotated[str, Header(max_length=1024)] = "",
):
    """List sessions or pass a percent-encoded stored-name substring in X-Backchannel-Search."""
    grant, _ = permission
    stmt = select(*_fields(Session, SESSION_FIELDS))
    if grant.session:
        stmt = stmt.where(Session.id == grant.session)
    if x_backchannel_search:
        query = unquote(x_backchannel_search)
        if "\0" in query:
            raise HTTPException(400, "Invalid search")
        stmt = stmt.where(Session.name.icontains(query, autoescape=True))
    stmt = stmt.order_by(Session.created_at.desc(), Session.id)
    return await _page(db, permission, "sessions", stmt, limit, offset)


async def _session(db, grant, session_id):
    if grant.session is not None and grant.session != session_id:
        raise HTTPException(404, "Session unavailable")
    if not await db.scalar(select(Session.id).where(Session.id == session_id)):
        raise HTTPException(404, "Session unavailable")


@router.get("/sessions/{session_id}")
async def metadata(session_id: UUID, permission: Access, db: Database):
    await _session(db, permission[0], session_id)
    stmt = select(*_fields(Session, SESSION_FIELDS)).where(Session.id == session_id)
    return await _page(db, permission, "session", stmt, 1, 0, session_id)


@router.get("/sessions/{session_id}/{resource}")
async def read(
    session_id: UUID, resource: Resource, permission: Access, db: Database,
    limit: Limit = 25, offset: Offset = 0,
):
    await _session(db, permission[0], session_id)
    return await _page(db, permission, resource, _resource_query(resource, session_id),
                       limit, offset, session_id)
