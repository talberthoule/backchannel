import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.services.llm import generate_text
from app.database import async_session
from app.models import Question, Session, Speaker, TranscriptEntry
from app.services.agents import prompt_layout
from app.services.agents.speaker_context import (
    build_speaker_aliases,
    format_speakers_list,
    format_transcript_segment,
    speaker_display_name,
)
from app.services.briefing_synthesis import agent_model_id
from app.services.insight_refiner import _apply_operations_in_db, editable_questions
from app.services.meeting_context import build_meeting_context_text
from app.services.speaker_name_rewriter import (
    build_speaker_label_replacements,
    rewrite_question_speaker_labels,
)

CONTEXT_CHANGE_FIELDS = {"name", "display_name", "display_name_enabled", "speaker_type", "is_user"}

# Mirrors ASK_ITEM_TYPE in app.routers.ask (ALP-178). Redeclared here rather
# than imported to avoid a services -> routers dependency for one string.
ASKED_ITEM_TYPE = "asked"

ENHANCEMENT_PROMPT_TEMPLATE = """You are re-evaluating a completed conversation after speaker context was corrected.

The user may have renamed speakers, merged duplicate detected speakers, or corrected whether a speaker is an internal participant or an external participant.

## Meeting Context
{meeting_context_text}

Your job:
- Ingest the current insights and the full transcript.
- Use the corrected speaker roster and transcript speaker metadata.
- Identify insights that should change because a statement was misattributed or because team/external context changes the interpretation.
- Mark every created, modified, or dismissed insight as enhanced by returning `"enhanced": true` in each operation.

Critical interpretation rules:
- Transcript lines are tagged with a participant tag, like `[S3]: ...`; Corrected Speakers binds each tag to a name and a side.
- A `team` speaker is an internal speaker from the user's organization.
- An `external` speaker is outside the internal team; use Meeting Context to decide whether they are a client, vendor, partner, candidate, or other participant.
- Do not treat external statements as client evidence unless the Meeting Context or transcript supports that.
- Never write a participant tag in text a person reads; use the name from Corrected Speakers.
- Do not change the item_type/category/tag of an existing insight. Enhancement should add corrected context, adjusted text, dismissal state, or a new enhanced insight, while preserving the original tag on existing items.
- If an opportunity was based only on a team-member summary, do not convert the existing opportunity into another type. Dismiss it if it is unsupported, enrich/adjust it if the corrected context still supports it, or create a separate enhanced question/observation if useful.
- If an insight is clearly bad, stale, duplicative, or no longer supported after corrected speaker context, dismiss it.
- Do not touch dismissed insights.

## Corrected Speakers
{speakers_text}

## Current Insights
{insights_json}

## Full Transcript
{transcript_text}

## Output Format
Return a JSON array of operation objects. If nothing should change, return `[]`.

Operations:
{{"op": "answer", "id": "<insight-uuid>", "answer_summary": "what we learned", "needs_followup": true/false, "followup": "next question if needed", "enhanced": true}}
{{"op": "enrich", "id": "<insight-uuid>", "additional_context": "new supporting evidence from corrected context", "reason": "why this matters", "enhanced": true}}
{{"op": "adjust", "id": "<insight-uuid>", "new_text": "updated insight text", "new_rationale": "updated rationale", "new_source_context": "updated source context", "reason": "what changed after speaker correction", "enhanced": true}}
{{"op": "dismiss", "id": "<insight-uuid>", "reason": "why corrected speaker context makes this insight bad, stale, duplicative, or unsupported", "enhanced": true}}
{{"op": "create", "item_type": "question|observation|opportunity|action_item", "question": "the insight text", "rationale": "why this matters", "source_context": "what was said", "enhanced": true}}
{{"op": "merge", "keep_id": "<uuid-to-keep>", "remove_id": "<uuid-to-remove>", "merged_text": "combined text", "reason": "why these are the same", "enhanced": true}}

Return ONLY valid JSON array, no other text.
"""


def _value(source: Any, field: str) -> Any:
    if isinstance(source, dict):
        return source.get(field)
    return getattr(source, field, None)


def speaker_update_changes_enhancement_context(speaker: Any, updates: dict[str, Any]) -> bool:
    for field in CONTEXT_CHANGE_FIELDS:
        if field in updates and updates[field] != _value(speaker, field):
            return True
    return False


async def mark_speaker_context_dirty_if_completed(db: AsyncSession, session_id: uuid.UUID) -> bool:
    session = await db.get(Session, session_id)
    if not session or session.state != "completed":
        return False
    session.speaker_context_dirty = True
    session.speaker_context_version = (
        getattr(session, "speaker_context_version", 0) or 0
    ) + 1
    return True


def build_enhancement_prompt(
    speakers: list[dict],
    insights: list[dict],
    transcript_lines: list[dict],
    meeting_context_text: str | None = None,
) -> tuple[str | None, str]:
    """``(system, user)`` for one enhancement batch.

    This template kept its whole Output Format block -- about 1,600 chars of
    operation contract -- below the insight corpus and the full transcript, so
    a run of several batches re-sent the contract behind data that changes
    every batch. Splitting it puts the contract in the prefix (ALP-285).
    """
    aliases = build_speaker_aliases(speakers)
    speakers_text = format_speakers_list(speakers, aliases)
    insights_json = json.dumps(insights, indent=2)
    transcript_text = "\n".join(
        format_transcript_segment(
            line.get("text", ""),
            line.get("speaker_name"),
            speaker_id=line.get("speaker_id"),
            speaker_type=line.get("speaker_type"),
            alias=aliases.get(str(line.get("speaker_id") or "")),
        )
        for line in transcript_lines
    ) or "(No transcript)"

    return prompt_layout.format_layers(
        ENHANCEMENT_PROMPT_TEMPLATE,
        meeting_context_text=meeting_context_text or build_meeting_context_text(),
        speakers_text=speakers_text,
        insights_json=insights_json,
        transcript_text=transcript_text,
    )


@dataclass(frozen=True, repr=False)
class SpeakerContext:
    session_id: uuid.UUID
    speakers: list[dict]
    transcript: list[dict]
    meeting: str


async def load_speaker_context(db, session_id):
    session = await db.get(Session, session_id)
    if not session:
        raise ValueError("Session not found")
    roster = await db.execute(
        select(Speaker).where(Speaker.session_id == session_id).order_by(Speaker.created_at)
    )
    transcript = await db.execute(
        select(TranscriptEntry)
        .where(TranscriptEntry.session_id == session_id)
        .options(selectinload(TranscriptEntry.speaker))
        .order_by(TranscriptEntry.sequence)
    )
    return SpeakerContext(
        session_id,
        [_speaker_dict(s) for s in roster.scalars().all()],
        [_transcript_dict(e) for e in transcript.scalars().all()],
        build_meeting_context_text(session),
    )


async def run_speaker_context_batch(
    session_id: uuid.UUID,
    question_ids: list[uuid.UUID],
    mapping_revision_id: uuid.UUID,
    apply_db: AsyncSession,
    model_id: str | None = None,
    *,
    context: SpeakerContext | None = None,
) -> dict:
    """Revalidate one assigned insight batch in the caller's transaction.

    The model defaults to whatever the synthesizer agent row is set to, which is
    what makes this pass visible and selectable in Admin (ALP-157). model_id
    overrides that, which lets the revalidation runner retry a quota-blocked
    batch on a self-hosted fallback model (ALP-129) without this function
    needing to know anything about that policy.
    """
    async with async_session() as db:
        context = context or await load_speaker_context(db, session_id)
        if context.session_id != session_id:
            raise ValueError("Transcript context belongs to a different session")
        speakers = context.speakers
        questions_result = await db.execute(
            select(Question)
            .where(
                Question.session_id == session_id,
                Question.id.in_(question_ids),
                # Enhance Insights runs the same mutation handlers as the
                # synthesizer; the operator's own live-chat Q&A must not be
                # rewritten by it either (ALP-178).
                Question.item_type != ASKED_ITEM_TYPE,
            )
            .order_by(Question.created_at)
        )
        questions = list(questions_result.scalars().all())
        aliases = build_speaker_aliases(speakers)
        system, prompt = build_enhancement_prompt(
            speakers,
            [_insight_dict(question, aliases) for question in questions],
            context.transcript,
            context.meeting,
        )

    # The synthesizer owns this kind of work: both reconcile and enrich saved
    # insights through the same operation vocabulary, so this pass runs
    # whatever model that agent is set to rather than pinning its own.
    # An explicit override wins and skips the lookup entirely: the caller has
    # already decided which model this attempt uses, and re-resolving would
    # hand back the very model it is falling back from.
    if model_id is None:
        model_id = await agent_model_id("synthesizer")

    raw = await generate_text(
        model_id,
        prompt,
        system=system,
        session_id=session_id,
        source="speaker_context_enhancer",
    )
    applied = await _apply_operations_in_db(
        apply_db,
        session_id,
        _parse_ops(raw),
        questions,
        agent_source="speaker_context_enhancer",
        enhanced=True,
    )

    affected_ids = {str(q.id) for q in questions}
    created_ids: set[str] = set()
    for operation in applied:
        affected_id = operation.get("id") or operation.get("keep_id")
        if affected_id:
            affected_ids.add(str(affected_id))
        ws_data = operation.get("ws_data")
        if isinstance(ws_data, dict) and ws_data.get("id"):
            created_ids.add(str(ws_data["id"]))
            affected_ids.add(str(ws_data["id"]))

    replacements = build_speaker_label_replacements(speakers)
    changed_ids: set[str] = set()
    affected = await editable_questions(apply_db, session_id, [uuid.UUID(qid) for qid in affected_ids])
    for question_id, question in affected.items():
        if rewrite_question_speaker_labels(
            question,
            replacements,
            now=datetime.now(timezone.utc),
            enhanced=True,
        ):
            changed_ids.add(question_id)
        question.speaker_mapping_revision_id = mapping_revision_id

    enhanced_ids = changed_ids | created_ids | {
        str(operation.get("id") or operation.get("keep_id"))
        for operation in applied
        if operation.get("applied") and (operation.get("id") or operation.get("keep_id"))
    }
    return {
        "processed_entries": len(questions),
        "applied_operations": len(applied) + len(changed_ids),
        "enhanced_insights": len(enhanced_ids),
    }


def _speaker_dict(speaker: Speaker) -> dict:
    return {
        "id": str(speaker.id),
        "name": speaker.name,
        "role": speaker.role,
        "speaker_type": speaker.speaker_type,
        "display_name": speaker.display_name,
        "display_name_enabled": speaker.display_name_enabled,
    }


def _insight_dict(question: Question, aliases: dict[str, str] | None = None) -> dict:
    """One insight as the enhancement prompt sees it.

    ``speaker`` used to be the whole rendered legend line, which repeated the
    UUID already in ``speaker_id`` -- two copies of a 36-character id on every
    insight, on every batch. With a roster to derive from, both collapse to
    the participant tag the transcript lines already use (ALP-282).
    """
    speaker_ref = str(question.speaker_id) if question.speaker_id else None
    if speaker_ref and aliases:
        speaker_ref = aliases.get(speaker_ref, speaker_ref)
    return {
        "id": str(question.id),
        "item_type": question.item_type,
        "question": question.question,
        "rationale": question.rationale,
        "source_context": question.source_context,
        "speaker": speaker_ref,
        "dismissed": question.dismissed,
        "answered": question.answered,
        "answer_summary": question.answer_summary,
        "enhanced": question.enhanced,
        "agent_source": question.agent_source,
    }


def _transcript_dict(entry: TranscriptEntry) -> dict:
    speaker = _speaker_dict(entry.speaker) if entry.speaker else None
    return {
        "text": entry.text,
        "speaker_name": speaker_display_name(speaker) if speaker else "Unknown",
        "speaker_id": str(entry.speaker_id) if entry.speaker_id else None,
        "speaker_type": speaker["speaker_type"] if speaker else None,
    }


def _parse_ops(raw: str) -> list[dict]:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
    if raw.endswith("```"):
        raw = raw[:-3]
    raw = raw.strip()
    if not raw or raw == "[]":
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("[")
        end = raw.rfind("]")
        if start == -1 or end == -1:
            return []
        try:
            parsed = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            return []
    return parsed if isinstance(parsed, list) else []
