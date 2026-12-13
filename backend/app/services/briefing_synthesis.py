"""Shared synthesis storage plus the post-call dual-lens briefing pipeline."""

from __future__ import annotations

import json
import logging
import re
import uuid
from hashlib import blake2b
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import async_session
from app.models import AgentConfig, Directive, InsightCluster, Question, Session, SessionAgentOverride, SessionSynthesis, Speaker, TranscriptEntry
from app.services.agents.prompts import BRIEF_ARBITER_PROMPT, BRIEF_DISCOVERY_LENS_PROMPT, BRIEF_MEETING_LENS_PROMPT
from app.services.agents.speaker_context import (
    alias_to_id,
    build_speaker_aliases,
    format_speakers_list,
    format_transcript_segment,
    speaker_display_name,
)
from app.services.llm import generate_json, provider_for
from app.services.meeting_context import build_meeting_context_text, format_prompt_layers
from app.services.provider_errors import PROVIDER_ERROR_TYPES, provider_error_message
from app.services.session_manager import get_document_summaries

logger = logging.getLogger(__name__)

BRIEF_MEETING_LENS_SLUG = "brief_meeting_lens"
BRIEF_DISCOVERY_LENS_SLUG = "brief_discovery_lens"
BRIEF_ARBITER_SLUG = "brief_arbiter"
BRIEF_AGENT_SLUGS = {BRIEF_MEETING_LENS_SLUG, BRIEF_DISCOVERY_LENS_SLUG, BRIEF_ARBITER_SLUG}
SYNTHESIS_MODES = {"live", "post_call"}
SynthesisMode = Literal["live", "post_call"]
BRIEF_ITEM_FIELDS = (
    "top_outcomes",
    "client_objectives",
    "top_opportunities",
    "risks_blockers",
    "action_plan",
    "unresolved_discovery_questions",
    "strategic_signals",
)
SYNTHESIS_OWNER_FIELDS = (
    *BRIEF_ITEM_FIELDS,
    "signal_history",
    "lens_meeting",
    "lens_discovery",
)
SIGNAL_HISTORY_SECTIONS = (
    "strategic_signals",
    "risks_blockers",
    "unresolved_discovery_questions",
    "top_opportunities",
    "action_plan",
)
SIGNAL_HISTORY_MAX_ENTRIES = 200
BRIEF_INSIGHTS_BUDGET_CHARS = 12000
BRIEF_SIGNAL_HISTORY_BUDGET_CHARS = 6000


class EvidenceRef(BaseModel):
    id: str = ""
    transcript_id: str = ""
    insight_id: str = ""
    source_id: str = ""
    type: str = ""
    quote: str = ""
    note: str = ""


class BriefItem(BaseModel):
    title: str = ""
    summary: str = ""
    rationale: str = ""
    owner: str = ""
    status: str = ""
    # Live strategic signals only: the model's own ranking across all of its
    # sections, 1 being the most important right now. The live panel shows the
    # lowest few; the rest become insight rows. 0 means the model did not rank
    # it, which sorts it after everything it did.
    priority: int = 0
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)


class BriefLensOutput(BaseModel):
    top_outcomes: list[BriefItem] = Field(default_factory=list)
    client_objectives: list[BriefItem] = Field(default_factory=list)
    top_opportunities: list[BriefItem] = Field(default_factory=list)
    risks_blockers: list[BriefItem] = Field(default_factory=list)
    action_plan: list[BriefItem] = Field(default_factory=list)
    unresolved_discovery_questions: list[BriefItem] = Field(default_factory=list)
    strategic_signals: list[BriefItem] = Field(default_factory=list)
    notes: str = ""


class BriefClusterOutput(BaseModel):
    title: str = ""
    summary: str = ""
    priority: int = 0
    confidence: str = "medium"
    related_question_ids: list[str] = Field(default_factory=list)
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)


class BriefArbiterOutput(BriefLensOutput):
    insight_clusters: list[BriefClusterOutput] = Field(default_factory=list)
    arbiter_notes: str = ""
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)


class SynthesisContext(BaseModel):
    meeting_context_text: str
    transcript_text: str
    directives_text: str
    document_summaries: str
    speakers_text: str
    insights_text: str
    owner_ids_by_tag: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    speaker_names_by_id: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)


def agent_config_enabled(agent_configs: dict[str, Any], slug: str) -> bool:
    cfg = agent_configs.get(slug)
    return bool(cfg and cfg.enabled)


async def load_agent_configs(session_id: uuid.UUID | None = None) -> dict[str, Any]:
    async with async_session() as db:
        result = await db.execute(select(AgentConfig).order_by(AgentConfig.display_order))
        configs = {agent.slug: _agent_config_snapshot(agent) for agent in result.scalars().all()}

        if session_id:
            override_result = await db.execute(
                select(SessionAgentOverride).where(SessionAgentOverride.session_id == session_id)
            )
            overrides = {override.agent_slug: override.enabled for override in override_result.scalars().all()}
            for slug, enabled in overrides.items():
                if slug in configs:
                    configs[slug].enabled = enabled

        return configs


async def agent_model_id(slug: str) -> str:
    """The model an agent row is set to, for a feature that borrows it.

    Some user-initiated features are the on-demand form of work an agent
    already owns, so they run whatever model that agent is set to instead of
    pinning their own. Only model_id is borrowed, never enabled: these are
    buttons, and turning an interval agent off should not silently break one.

    Deliberately session-agnostic. Per-session overrides only flip enabled,
    which is the one field this ignores, so there is no session to take into
    account and no query worth spending on one.

    A missing or blank row stays unselected so the shared LLM boundary can
    direct the user to the visible agent setting.
    """
    cfg = (await load_agent_configs()).get(slug)
    return cfg.model_id if cfg else ""


def _agent_config_snapshot(agent: AgentConfig):
    return SimpleNamespace(
        slug=agent.slug,
        name=agent.name,
        description=agent.description,
        agent_type=agent.agent_type,
        model_id=agent.model_id,
        prompt=agent.prompt,
        enabled=agent.enabled,
        sub_types=agent.sub_types,
        lenses=getattr(agent, "lenses", ""),
        knowledge_source_ids=getattr(agent, "knowledge_source_ids", ""),
        interval_seconds=agent.interval_seconds,
        display_order=agent.display_order,
    )


async def get_session_synthesis(session_id: uuid.UUID, mode: str = "post_call") -> SessionSynthesis | None:
    _validate_synthesis_mode(mode)
    async with async_session() as db:
        result = await db.execute(
            select(SessionSynthesis)
            .where(SessionSynthesis.session_id == session_id, SessionSynthesis.mode == mode)
            .options(selectinload(SessionSynthesis.clusters))
        )
        synthesis = result.scalar_one_or_none()
        if synthesis is None:
            return None
        speaker_result = await db.execute(select(Speaker).where(Speaker.session_id == session_id))
        speaker_names = _speaker_owner_names(speaker_result.scalars().all())
    return _normalize_synthesis_owners(synthesis, speaker_names)


async def run_session_synthesis(
    session_id: uuid.UUID,
    mode: SynthesisMode = "post_call",
    agent_configs: dict[str, Any] | None = None,
    transcript_window: str | None = None,
    directives: list[str] | None = None,
    doc_summaries: str | None = None,
    speakers: list[dict] | None = None,
    active_questions: list[dict] | None = None,
) -> SessionSynthesis | None:
    """Run the dual-lens briefing pipeline and persist the settled synthesis."""
    _validate_synthesis_mode(mode)
    if mode != "post_call":
        raise ValueError("Live synthesis is owned by the strategic_signals agent")
    from app.services.privacy import LocalOnlyModeError, allows_local_only, is_local_only

    agent_configs = agent_configs or await load_agent_configs(session_id)
    if not agent_config_enabled(agent_configs, BRIEF_ARBITER_SLUG):
        logger.info("Briefing synthesis skipped: arbiter agent is disabled or missing")
        return None

    model_ids = {
        slug: getattr(agent_configs.get(slug), "model_id", "")
        for slug in (
            BRIEF_MEETING_LENS_SLUG,
            BRIEF_DISCOVERY_LENS_SLUG,
            BRIEF_ARBITER_SLUG,
        )
    }
    unselected = [
        slug
        for slug, model_id in model_ids.items()
        if agent_config_enabled(agent_configs, slug) and not model_id
    ]
    if unselected:
        return await _persist_error_synthesis(
            session_id,
            mode,
            (
                f"{', '.join(unselected)} has no model selected. "
                "Choose a model for each enabled briefing role in Admin -> Agents."
            ),
            model_ids,
        )

    # Privacy First judges the arbiter's assigned model, not the mode itself: a
    # self-hosted model on this machine or LAN can settle the briefing without
    # an outside API call. The arbiter is the gate because it produces the
    # final view; a lens on a refused model is caught per-lens below and leaves
    # a partial briefing rather than failing the whole run.
    arbiter_model = agent_configs[BRIEF_ARBITER_SLUG].model_id
    if await is_local_only() and not await allows_local_only(arbiter_model):
        raise LocalOnlyModeError("call briefing synthesis", arbiter_model, BRIEF_ARBITER_SLUG)

    context = await _build_context(
        session_id,
        mode=mode,
        transcript_window=transcript_window,
        directives=directives,
        doc_summaries=doc_summaries,
        speakers=speakers,
        active_questions=active_questions,
    )
    if not context.transcript_text or context.transcript_text == "(No transcript yet)":
        return None

    meeting_cfg = agent_configs.get(BRIEF_MEETING_LENS_SLUG)
    discovery_cfg = agent_configs.get(BRIEF_DISCOVERY_LENS_SLUG)
    arbiter_cfg = agent_configs[BRIEF_ARBITER_SLUG]

    meeting_output = None
    discovery_output = None
    errors: list[str] = []

    async def run_lens(slug: str, cfg: AgentConfig | None, default_prompt: str) -> BriefLensOutput | None:
        if not cfg or not cfg.enabled:
            return None
        system, prompt = format_prompt_layers(
            cfg.prompt or default_prompt,
            context.meeting_context_text,
            mode=mode,
            speakers_text=context.speakers_text,
            directives_text=context.directives_text,
            document_summaries=context.document_summaries,
            insights_text=context.insights_text,
            transcript_text=context.transcript_text,
        )
        try:
            return await generate_json(
                cfg.model_id,
                prompt,
                BriefLensOutput,
                schema_hint=_response_contract(BriefLensOutput),
                session_id=session_id,
                source=slug,
                system=system,
            )
        except Exception as exc:
            logger.error("[%s] briefing lens failed: %s", slug, type(exc).__name__)
            errors.append(f"{slug}: {_failure_text(cfg.model_id, exc)}")
            return None

    import asyncio

    meeting_output, discovery_output = await asyncio.gather(
        run_lens(BRIEF_MEETING_LENS_SLUG, meeting_cfg, BRIEF_MEETING_LENS_PROMPT),
        run_lens(BRIEF_DISCOVERY_LENS_SLUG, discovery_cfg, BRIEF_DISCOVERY_LENS_PROMPT),
    )

    if meeting_output is None and discovery_output is None:
        return await _persist_error_synthesis(
            session_id,
            mode,
            "; ".join(errors) or "Both briefing lenses failed or are disabled.",
            {
                BRIEF_MEETING_LENS_SLUG: getattr(meeting_cfg, "model_id", ""),
                BRIEF_DISCOVERY_LENS_SLUG: getattr(discovery_cfg, "model_id", ""),
                BRIEF_ARBITER_SLUG: arbiter_cfg.model_id,
            },
        )

    arbiter_system, arbiter_prompt = format_prompt_layers(
        arbiter_cfg.prompt or BRIEF_ARBITER_PROMPT,
        context.meeting_context_text,
        mode=mode,
        meeting_lens_json=_model_json(meeting_output),
        discovery_lens_json=_model_json(discovery_output),
    )
    # Keep the short tags in the model-to-model prompt, even on the error
    # path that saves drafts after a failed arbiter call.
    for draft in (meeting_output, discovery_output):
        if draft is not None:
            bind_speaker_tags(draft, context)
    try:
        arbiter_output = await generate_json(
            arbiter_cfg.model_id,
            arbiter_prompt,
            BriefArbiterOutput,
            schema_hint=_response_contract(BriefArbiterOutput),
            session_id=session_id,
            source=BRIEF_ARBITER_SLUG,
            reasoning_effort=(
                "high" if arbiter_cfg.model_id in {"gpt-5.6-sol", "gpt-6.2-sol"} else None
            ),
            system=arbiter_system,
        )
    except Exception as exc:
        logger.error("[brief_arbiter] failed: %s", type(exc).__name__)
        errors.append(f"{BRIEF_ARBITER_SLUG}: {_failure_text(arbiter_cfg.model_id, exc)}")
        return await _persist_error_synthesis(
            session_id,
            mode,
            "; ".join(errors),
            {
                BRIEF_MEETING_LENS_SLUG: getattr(meeting_cfg, "model_id", ""),
                BRIEF_DISCOVERY_LENS_SLUG: getattr(discovery_cfg, "model_id", ""),
                BRIEF_ARBITER_SLUG: arbiter_cfg.model_id,
            },
            meeting_output=meeting_output,
            discovery_output=discovery_output,
        )

    bind_speaker_tags(arbiter_output, context)
    status = "partial" if errors or meeting_output is None or discovery_output is None else "completed"
    return await _persist_synthesis(
        session_id=session_id,
        mode=mode,
        status=status,
        meeting_output=meeting_output,
        discovery_output=discovery_output,
        arbiter_output=arbiter_output,
        model_ids={
            BRIEF_MEETING_LENS_SLUG: getattr(meeting_cfg, "model_id", ""),
            BRIEF_DISCOVERY_LENS_SLUG: getattr(discovery_cfg, "model_id", ""),
            BRIEF_ARBITER_SLUG: arbiter_cfg.model_id,
        },
        error_message="; ".join(errors),
    )


async def _build_context(
    session_id: uuid.UUID,
    mode: str,
    transcript_window: str | None,
    directives: list[str] | None,
    doc_summaries: str | None,
    speakers: list[dict] | None,
    active_questions: list[dict] | None,
) -> SynthesisContext:
    async with async_session() as db:
        session = await db.get(Session, session_id)
        meeting_context_text = build_meeting_context_text(session)
        signal_history: list[dict] = []
        if mode == "post_call":
            result = await db.execute(
                select(SessionSynthesis.signal_history).where(
                    SessionSynthesis.session_id == session_id,
                    SessionSynthesis.mode == "live",
                )
            )
            signal_history = result.scalar_one_or_none() or []

        if directives is None:
            result = await db.execute(
                select(Directive.text).where(Directive.session_id == session_id, Directive.active.is_(True))
            )
            directives = list(result.scalars().all())

        if doc_summaries is None:
            doc_summaries = await get_document_summaries(session_id, db)

        if speakers is None:
            result = await db.execute(
                select(Speaker).where(Speaker.session_id == session_id).order_by(Speaker.created_at)
            )
            speakers = [speaker_dict(s) for s in result.scalars().all()]

        aliases = build_speaker_aliases(speakers)
        owner_names = {str(s["id"]): speaker_display_name(s) for s in speakers if s.get("id")}
        if active_questions is None:
            result = await db.execute(
                select(Question)
                .where(Question.session_id == session_id, Question.dismissed.is_(False))
                .order_by(Question.created_at)
            )
            questions = list(result.scalars().all())
            active_questions = [_question_dict(q) for q in questions]

        if transcript_window is None:
            result = await db.execute(
                select(TranscriptEntry)
                .where(TranscriptEntry.session_id == session_id)
                .options(selectinload(TranscriptEntry.speaker))
                .order_by(TranscriptEntry.sequence)
            )
            transcript_entries = list(result.scalars().all())
            transcript_text = _format_transcript_entries(
                transcript_entries, aliases
            )
        else:
            transcript_text = transcript_window

    # Shared intentionally: the live strategic-signals prompt also gets bounded rich JSON.
    insights_text = _format_insights(active_questions or [])
    if mode == "post_call":
        # Owner UUIDs in stored live history do not belong in model prompts.
        signal_history = [
            {**item, "owner": _normalize_owner(item["owner"], owner_names)} if "owner" in item else item
            for item in signal_history
        ]
        insights_text = (
            f"Saved insights:\n{insights_text}\n\n"
            "Live strategic signal history "
            "(count means observed card occurrences, not completed cycles):\n"
            f"{_format_signal_history(signal_history)}"
        )

    return SynthesisContext(
        meeting_context_text=meeting_context_text,
        transcript_text=transcript_text,
        directives_text="\n".join(f"- {d}" for d in directives) if directives else "(No directives set)",
        document_summaries=doc_summaries or "(No documents uploaded)",
        speakers_text=format_speakers_list(speakers, aliases),
        owner_ids_by_tag=alias_to_id(aliases),
        speaker_names_by_id=owner_names,
        insights_text=insights_text,
    )


def speaker_dict(speaker: Speaker) -> dict:
    return {
        "id": str(speaker.id),
        "name": speaker.name,
        "role": speaker.role,
        "speaker_type": speaker.speaker_type,
        "display_name": speaker.display_name,
        "display_name_enabled": speaker.display_name_enabled,
    }


def _speaker_owner_names(speakers: list[Speaker]) -> dict[str, str]:
    return {
        str(speaker.id): speaker_display_name(speaker_dict(speaker))
        for speaker in speakers
    }


_OWNER_TAG = re.compile(r"(?:S[0-9]+|\[S[0-9]+\])", re.ASCII | re.IGNORECASE)


# Bare S-numbers can also be product names or severity codes. Require a
# speaker attribution for bare tags. Bracketed tags use our transcript syntax.
_SPEAKER_MENTION = re.compile(
    r"(?<![\w./-])(?<!AWS )(?:\[(S[0-9]+)\]|(S[0-9]+)(?=\s+(?:"
    r"agreed|approved|asked|committed|confirmed|declined|explained|flagged|"
    r"mentioned|noted|objected|offered|proposed|raised|refused|refuses|"
    r"rejected|reported|requested|said|selected|stated|suggested|will\s+not\s+allow"
    r")\b))(?!\w)",
    re.IGNORECASE,
)


def bind_speaker_tags(output: BriefLensOutput, context: SynthesisContext) -> None:
    """Bind new cards using the original prompt roster. Preserve verbatim evidence."""
    def display_name(match: re.Match) -> str:
        tag = (match[1] or match[2]).casefold()
        speaker_id = context.owner_ids_by_tag.get(tag)
        return context.speaker_names_by_id.get(speaker_id, match[0]) if speaker_id else match[0]

    for section in BRIEF_ITEM_FIELDS:
        for item in getattr(output, section):
            owner = item.owner.strip()
            if _OWNER_TAG.fullmatch(owner):
                item.owner = context.owner_ids_by_tag.get(owner.strip("[]").casefold(), "")
            # A single pass also keeps display names containing tags or backslashes literal.
            for field in ("title", "summary", "rationale"):
                setattr(item, field, _SPEAKER_MENTION.sub(display_name, getattr(item, field)))


def _normalize_owner(value: object, speaker_names: dict[str, str]) -> str:
    owner = str(value or "").strip()
    # Historical aliases have no roster snapshot. Merges can change their
    # meaning, so never infer ownership from the current row order.
    if _OWNER_TAG.fullmatch(owner):
        return ""
    try:
        owner_id = str(uuid.UUID(owner))
    except ValueError:
        return owner
    return speaker_names.get(owner_id, "")


def _normalize_owner_data(value: object, speaker_names: dict[str, str]):
    if isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = _normalize_owner_data(item, speaker_names)
        return value
    if isinstance(value, dict):
        for key, item in value.items():
            value[key] = (
                _normalize_owner(item, speaker_names)
                if key == "owner"
                else _normalize_owner_data(item, speaker_names)
            )
        return value
    return value


def _normalize_synthesis_owners(
    synthesis: SessionSynthesis,
    speaker_names: dict[str, str],
) -> SessionSynthesis:
    for field in SYNTHESIS_OWNER_FIELDS:
        setattr(
            synthesis,
            field,
            _normalize_owner_data(getattr(synthesis, field), speaker_names),
        )
    return synthesis


def _question_dict(question: Question) -> dict:
    return {
        "id": str(question.id),
        "item_type": question.item_type,
        "question": question.question,
        "rationale": question.rationale,
        "source_context": question.source_context,
        "answered": question.answered,
        "answer_summary": question.answer_summary,
        "needs_followup": question.needs_followup,
        "followup_question": question.followup_question,
        "offering_match": question.offering_match,
        "vote": question.vote,
        "agent_source": question.agent_source,
    }


def _format_transcript_entries(
    entries: list[TranscriptEntry],
    aliases: dict[str, str] | None = None,
) -> str:
    """The post-call transcript, with a line reference the lenses can cite.

    This carried a second UUID per line - transcript_id, alongside the
    speaker's - which made the briefing variant the most expensive rendering
    of the transcript in the app. Nothing has ever resolved that id: it lands
    verbatim in EvidenceRef.transcript_id and its only consumer uses the
    string for set-intersection card dedup. The sequence number identifies the
    same row through (session_id, sequence), so it is what goes out now
    (ALP-282).
    """
    if not entries:
        return "(No transcript yet)"
    lines = []
    for entry in entries:
        speaker = speaker_dict(entry.speaker) if entry.speaker else None
        segment = format_transcript_segment(
            entry.text,
            speaker.get("name") if speaker else "Unknown",
            speaker_id=str(entry.speaker_id) if entry.speaker_id else None,
            speaker_type=speaker.get("speaker_type") if speaker else None,
            alias=(aliases or {}).get(str(entry.speaker_id or "")),
        )
        lines.append(f"[{entry.sequence}] {segment}")
    return "\n".join(lines)


def _format_insights(
    items: list[dict],
    budget: int = BRIEF_INSIGHTS_BUDGET_CHARS,
) -> str:
    if not items:
        return "(No saved insights yet)"
    fields = (
        "id",
        "item_type",
        "question",
        "rationale",
        "source_context",
        "answered",
        "answer_summary",
        "needs_followup",
        "followup_question",
        "offering_match",
        "vote",
        "agent_source",
    )
    normalized = [
        {
            field: item.get(
                field,
                False if field in {"answered", "needs_followup"} else 0 if field == "vote" else "",
            )
            for field in fields
        }
        for item in items
    ]
    return _bounded_json(normalized, budget)


def _format_signal_history(
    items: list[dict],
    budget: int = BRIEF_SIGNAL_HISTORY_BUDGET_CHARS,
) -> str:
    if not items:
        return "(No live strategic signal history yet)"
    ordered = sorted(items, key=lambda item: item.get("last_seen", ""))
    return _bounded_json(ordered, budget)


def _bounded_json(items: list[dict], budget: int) -> str:
    kept: list[dict] = []
    rendered = json.dumps(
        {"items": [], "truncated": bool(items)},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    for item in reversed(items):
        candidate = [item, *kept]
        candidate_rendered = json.dumps(
            {"items": candidate, "truncated": len(candidate) < len(items)},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(candidate_rendered) > budget:
            if not kept:
                rendered = _clip_newest_item(item, budget) or rendered
            break
        kept = candidate
        rendered = candidate_rendered
    return rendered


def _clip_newest_item(item: dict, budget: int) -> str | None:
    clipped = json.loads(json.dumps(item))
    protected = {"id", "title", "question", "section", "last_seen", "count"}
    while True:
        rendered = json.dumps(
            {"items": [clipped], "truncated": True},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(rendered) <= budget:
            return rendered

        text_keys = [
            key
            for key, value in clipped.items()
            if isinstance(value, str) and value and key not in protected
        ]
        if not text_keys:
            collection_keys = [
                key
                for key, value in clipped.items()
                if isinstance(value, (list, dict)) and value
            ]
            if collection_keys:
                key = max(
                    collection_keys,
                    key=lambda name: len(json.dumps(clipped[name])),
                )
                clipped[key] = [] if isinstance(clipped[key], list) else {}
                continue
            text_keys = [
                key
                for key, value in clipped.items()
                if isinstance(value, str) and value
            ]
        if not text_keys:
            return None

        key = max(text_keys, key=lambda name: len(clipped[name]))
        value = clipped[key]
        keep = max(0, len(value) - (len(rendered) - budget) - 3)
        clipped[key] = f"{value[:keep]}..." if keep else ""


def _merge_signal_history(
    existing: list[dict],
    output: BriefArbiterOutput,
    captured_at: datetime,
    model_id: str,
) -> list[dict]:
    merged = [dict(item) for item in existing if isinstance(item, dict)]
    captured = captured_at.isoformat()

    for section in SIGNAL_HISTORY_SECTIONS:
        for item in getattr(output, section):
            body = item.model_dump()
            identity = _signal_identity(body.get("title") or body.get("summary"))
            if not identity:
                continue
            key = (section, identity)
            index = next(
                (
                    index
                    for index, saved in enumerate(merged)
                    if (
                        saved.get("section"),
                        _signal_identity(saved.get("title") or saved.get("summary")),
                    )
                    == key
                ),
                None,
            )
            previous = merged[index] if index is not None else {}
            saved = {
                "section": section,
                "title": body["title"],
                "summary": body["summary"],
                "rationale": body["rationale"],
                "owner": body["owner"],
                "status": body["status"],
                "evidence_refs": body["evidence_refs"],
                "first_seen": previous.get("first_seen", captured),
                "last_seen": captured,
                "count": int(previous.get("count", 0)) + 1,
                "model_id": model_id,
            }
            if index is None:
                merged.append(saved)
            else:
                merged[index] = saved

    merged.sort(key=lambda item: item.get("last_seen", ""))
    # ponytail: capped JSON history; use a snapshot table if raw or unbounded playback matters.
    return merged[-SIGNAL_HISTORY_MAX_ENTRIES:]


def _signal_identity(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip().rstrip(" .,:;!?")


def _failure_text(model_id: str, exc: Exception) -> str:
    """Actionable one-line failure text for briefing status strings."""
    if isinstance(exc, PROVIDER_ERROR_TYPES):
        return provider_error_message(provider_for(model_id), exc)
    return f"Briefing failed ({type(exc).__name__}). Check the model connection and retry."


def _response_contract(response_schema: type[BaseModel]) -> str:
    item = {
        "title": "short label",
        "summary": "one or two concise sentences",
        "rationale": "why this matters",
        "owner": "person or team if known, else empty string",
        "status": "open|blocked|done|unknown or empty string",
        "evidence_refs": [
            {
                "id": "transcript line number or insight_id if available",
                "transcript_id": "transcript line number in brackets, if available",
                "insight_id": "insight id if available",
                "source_id": "other source id if available",
                "type": "transcript|insight|document|directive or empty string",
                "quote": "short supporting quote if available",
                "note": "brief evidence note if useful",
            }
        ],
    }
    contract: dict[str, Any] = {
        "top_outcomes": [item],
        "client_objectives": [item],
        "top_opportunities": [item],
        "risks_blockers": [item],
        "action_plan": [item],
        "unresolved_discovery_questions": [item],
        "strategic_signals": [item],
        "notes": "brief lens notes or empty string",
    }
    if issubclass(response_schema, BriefArbiterOutput):
        contract["insight_clusters"] = [
            {
                "title": "theme name",
                "summary": "how related findings connect",
                "priority": 1,
                "confidence": "high|medium|low",
                "related_question_ids": ["insight uuid if available"],
                "evidence_refs": item["evidence_refs"],
            }
        ]
        contract["arbiter_notes"] = "how the lenses agreed, differed, and how the settled view was chosen"
        contract["evidence_refs"] = item["evidence_refs"]
    return (
        "Return exactly one valid JSON object. Use these keys and value shapes; use empty arrays or empty strings "
        "when there is no supported evidence. Do not include markdown or commentary.\n"
        f"{json.dumps(contract, indent=2)}"
    )


async def _persist_error_synthesis(
    session_id: uuid.UUID,
    mode: str,
    error_message: str,
    model_ids: dict[str, str],
    meeting_output: BriefLensOutput | None = None,
    discovery_output: BriefLensOutput | None = None,
) -> SessionSynthesis:
    return await _persist_synthesis(
        session_id=session_id,
        mode=mode,
        status="error",
        meeting_output=meeting_output,
        discovery_output=discovery_output,
        arbiter_output=BriefArbiterOutput(arbiter_notes="Briefing synthesis failed."),
        model_ids=model_ids,
        error_message=error_message,
    )


async def _persist_synthesis(
    session_id: uuid.UUID,
    mode: str,
    status: str,
    meeting_output: BriefLensOutput | None,
    discovery_output: BriefLensOutput | None,
    arbiter_output: BriefArbiterOutput,
    model_ids: dict[str, str],
    error_message: str = "",
) -> SessionSynthesis:
    now = datetime.now(timezone.utc)
    async with async_session() as db:
        await _lock_synthesis_scope(db, session_id, mode)
        result = await db.execute(
            select(SessionSynthesis)
            .where(SessionSynthesis.session_id == session_id, SessionSynthesis.mode == mode)
            .with_for_update()
        )
        synthesis = result.scalar_one_or_none()
        if synthesis is None:
            synthesis = SessionSynthesis(session_id=session_id, mode=mode, created_at=now)
            db.add(synthesis)

        if mode == "live" and status == "completed":
            synthesis.signal_history = _merge_signal_history(
                synthesis.signal_history or [],
                arbiter_output,
                now,
                model_ids.get("strategic_signals", ""),
            )

        synthesis.status = status
        synthesis.top_outcomes = _items_json(arbiter_output.top_outcomes)
        synthesis.client_objectives = _items_json(arbiter_output.client_objectives)
        synthesis.top_opportunities = _items_json(arbiter_output.top_opportunities)
        synthesis.risks_blockers = _items_json(arbiter_output.risks_blockers)
        synthesis.action_plan = _items_json(arbiter_output.action_plan)
        synthesis.unresolved_discovery_questions = _items_json(arbiter_output.unresolved_discovery_questions)
        synthesis.strategic_signals = _items_json(arbiter_output.strategic_signals)
        synthesis.evidence_refs = _evidence_refs_json(arbiter_output.evidence_refs)
        synthesis.lens_meeting = _model_dict(meeting_output)
        synthesis.lens_discovery = _model_dict(discovery_output)
        synthesis.arbiter_notes = arbiter_output.arbiter_notes
        synthesis.model_ids = model_ids
        synthesis.error_message = error_message
        synthesis.updated_at = now

        await db.flush()
        await db.execute(delete(InsightCluster).where(InsightCluster.synthesis_id == synthesis.id))
        for index, cluster in enumerate(arbiter_output.insight_clusters):
            db.add(
                InsightCluster(
                    synthesis_id=synthesis.id,
                    session_id=session_id,
                    title=cluster.title or f"Theme {index + 1}",
                    summary=cluster.summary,
                    priority=cluster.priority or index + 1,
                    confidence=cluster.confidence or "medium",
                    related_question_ids=cluster.related_question_ids,
                    evidence_refs=_evidence_refs_json(cluster.evidence_refs),
                )
            )

        await db.commit()

        result = await db.execute(
            select(SessionSynthesis)
            .where(SessionSynthesis.id == synthesis.id)
            .options(selectinload(SessionSynthesis.clusters))
        )
        synthesis = result.scalar_one()
        speaker_result = await db.execute(select(Speaker).where(Speaker.session_id == session_id))
        speaker_names = _speaker_owner_names(speaker_result.scalars().all())
    return _normalize_synthesis_owners(synthesis, speaker_names)


def _items_json(items: list[BriefItem]) -> list[dict]:
    return [item.model_dump() for item in items]


def _evidence_refs_json(items: list[EvidenceRef]) -> list[dict]:
    return [item.model_dump() for item in items]


def _model_dict(model: BaseModel | None) -> dict:
    return model.model_dump() if model else {}


def _model_json(model: BaseModel | None) -> str:
    return json.dumps(_model_dict(model), indent=2)


def _validate_synthesis_mode(mode: str):
    if mode not in SYNTHESIS_MODES:
        raise ValueError(f"Unsupported synthesis mode: {mode}")


async def _lock_synthesis_scope(db, session_id: uuid.UUID, mode: str):
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return
    key = _synthesis_lock_key(session_id, mode)
    await db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": key})


def _synthesis_lock_key(session_id: uuid.UUID, mode: str) -> int:
    digest = blake2b(f"session_synthesis:{session_id}:{mode}".encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, byteorder="big", signed=True)
