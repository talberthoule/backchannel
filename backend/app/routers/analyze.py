import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Question, Session, Speaker, TranscriptEntry
from app.services.agents.consolidated_analyst import ConsolidatedAnalystAgent
from app.services.agents.opportunity_specialist import configured_source_ids, run_opportunity_specialist_cycle
from app.services.agents.speaker_context import build_speaker_aliases, format_transcript_segment, speaker_display_name
from app.services.briefing_synthesis import load_agent_configs, speaker_dict
from app.services.meeting_context import build_meeting_context_text, should_match_offerings
from app.services.session_manager import get_active_directives
from app.services.speaker_name_rewriter import INSIGHT_SPEAKER_TEXT_FIELDS, replace_speaker_labels
from app.services.transcript_refiner import REFINER_SLUG, refine_session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sessions/{session_id}/analyze", tags=["analyze"])


@router.post("")
async def analyze_transcript(session_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Analyze an imported transcript: generate questions, track answers, surface insights."""
    session = await db.get(Session, session_id)
    if not session:
        raise HTTPException(404, "Session not found")

    # Load transcript
    result = await db.execute(
        select(TranscriptEntry)
        .where(TranscriptEntry.session_id == session_id)
        .order_by(TranscriptEntry.sequence)
    )
    entries = result.scalars().all()
    if not entries:
        raise HTTPException(400, "No transcript entries to analyze")

    configs = await load_agent_configs(session_id)
    # Analyze is an explicit request, independent of the live interval switch.
    analyst = ConsolidatedAnalystAgent.from_config(
        configs.get("consolidated_analyst"),
        session_id=session_id,
        meeting_context_text=build_meeting_context_text(session),
        meeting_type=session.meeting_type,
    )
    if not analyst.enabled_types:
        raise HTTPException(400, "Enable at least one analyst lens for this meeting type.")

    # Apply the optional refiner to tokenized text before analysis.
    refiner_cfg = configs.get(REFINER_SLUG)
    if refiner_cfg and refiner_cfg.enabled and refiner_cfg.model_id:
        await refine_session(db, session_id, refiner_cfg.model_id)
        await db.commit()
        result = await db.execute(
            select(TranscriptEntry)
            .where(TranscriptEntry.session_id == session_id)
            .order_by(TranscriptEntry.sequence)
        )
        entries = result.scalars().all()

    directives = await get_active_directives(session_id, db)
    result = await db.execute(select(Speaker).where(Speaker.session_id == session_id))
    speakers = [speaker_dict(s) for s in result.scalars().all()]
    aliases = build_speaker_aliases(speakers)
    transcript = "\n".join(
        format_transcript_segment(entry.text, alias=aliases.get(str(entry.speaker_id)))
        for entry in entries
    )
    items = await analyst.run_cycle(
        transcript_window=transcript,
        directives=directives,
        doc_summaries="",
        speakers=speakers,
        imported=True,
    )
    names = {aliases[s["id"]]: speaker_display_name(s) for s in speakers}
    questions = []
    for item in items:
        for field in INSIGHT_SPEAKER_TEXT_FIELDS:
            if item.get(field):
                item[field] = replace_speaker_labels(item[field], names)
        questions.extend(_imported_questions(session_id, item))
    db.add_all(questions)

    # Mark session as completed
    session.state = "completed"
    session.ended_at = datetime.now(timezone.utc)
    if not session.started_at:
        session.started_at = datetime.now(timezone.utc)
    await db.commit()

    await _match_imported_opportunities(
        session_id, session.meeting_type, configs.get("opportunity_specialist"), questions,
    )
    return {"analyzed": len(questions), "session_id": str(session_id)}


async def _match_imported_opportunities(
    session_id: uuid.UUID, meeting_type: str, specialist, questions: list[Question],
) -> None:
    if not specialist or not specialist.enabled or not specialist.model_id:
        return
    if not should_match_offerings(meeting_type):
        return
    opportunities = [q.id for q in questions if q.item_type == "opportunity"]
    if not opportunities:
        return
    # The specialist reads committed rows in a separate session. Failure
    # here must not cause the caller to retry an already saved analysis.
    try:
        await run_opportunity_specialist_cycle(
            session_id,
            model_override=specialist.model_id,
            knowledge_source_ids=configured_source_ids(specialist),
            opportunity_ids=opportunities,
        )
    except Exception as exc:
        logger.warning("Imported opportunity matching failed (%s)", type(exc).__name__)


def _imported_questions(session_id: uuid.UUID, item: dict) -> list[Question]:
    provenance = {
        "session_id": session_id,
        "item_type": item["item_type"],
        "agent_source": item["agent_source"],
        "lens_label": item["lens_label"][:120],
    }
    question = Question(
        **provenance,
        question=item["question"],
        rationale=item.get("rationale", ""),
        source_context=item.get("source_context", ""),
        speaker_id=uuid.UUID(item["speaker_id"]) if item.get("speaker_id") else None,
    )
    answer = (item.get("answer_summary") or "").strip()
    if item["item_type"] != "question" or not answer:
        return [question]

    question.answered = True
    question.answer_summary = answer
    question.needs_followup = item.get("needs_followup", False)
    question.followup_question = (item.get("followup_question") or "").strip()
    if not question.needs_followup or not question.followup_question:
        return [question]
    followup = Question(
        **provenance,
        question=question.followup_question,
        rationale=f"Follow-up to: {question.question}",
        source_context=answer,
        needs_followup=True,
    )
    return [question, followup]
