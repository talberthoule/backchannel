"""Single-call live strategic-signals synthesis."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.services.agents.prompts import STRATEGIC_SIGNALS_PROMPT
from app.services.agents.signal_insights import sync_signal_insights
from app.services.briefing_synthesis import (
    BriefArbiterOutput,
    bind_speaker_tags,
    _build_context,
    _persist_synthesis,
    _response_contract,
    load_agent_configs,
)
from app.services.llm import generate_json, provider_for
from app.services.meeting_context import format_prompt_layers
from app.services.privacy import LocalOnlyModeError, allows_local_only, is_local_only
from app.services.provider_errors import PROVIDER_ERROR_TYPES, provider_error_message

logger = logging.getLogger(__name__)

STRATEGIC_SIGNALS_SLUG = "strategic_signals"


async def run_strategic_signals_cycle(
    session_id: uuid.UUID,
    agent_configs: dict[str, Any] | None = None,
    transcript_window: str | None = None,
    directives: list[str] | None = None,
    doc_summaries: str | None = None,
    speakers: list[dict] | None = None,
    active_questions: list[dict] | None = None,
):
    """Run one live signals cycle.

    Returns ``(synthesis, {"created": [...], "updated": [...]})`` - the panel
    update and the signal insight rows the cycle filed - or ``None`` when the
    agent is disabled or there is nothing to read yet.
    """
    configs = agent_configs or await load_agent_configs(session_id)
    cfg = configs.get(STRATEGIC_SIGNALS_SLUG)
    if not cfg or not cfg.enabled:
        return None

    # Judge the agent's own model: a self-hosted one keeps the signals running
    # with the mode on, which is the whole point of Privacy First by destination.
    if await is_local_only() and not await allows_local_only(cfg.model_id):
        raise LocalOnlyModeError("live strategic signals", cfg.model_id, STRATEGIC_SIGNALS_SLUG)

    context = await _build_context(
        session_id,
        mode="live",
        transcript_window=transcript_window,
        directives=directives,
        doc_summaries=doc_summaries,
        speakers=speakers,
        active_questions=active_questions,
    )
    if not context.transcript_text or context.transcript_text == "(No transcript yet)":
        return None

    system, prompt = format_prompt_layers(
        cfg.prompt or STRATEGIC_SIGNALS_PROMPT,
        context.meeting_context_text,
        mode="live",
        speakers_text=context.speakers_text,
        directives_text=context.directives_text,
        document_summaries=context.document_summaries,
        insights_text=context.insights_text,
        transcript_text=context.transcript_text,
    )
    try:
        output = await generate_json(
            cfg.model_id,
            prompt,
            BriefArbiterOutput,
            schema_hint=_response_contract(BriefArbiterOutput),
            session_id=session_id,
            source=STRATEGIC_SIGNALS_SLUG,
            system=system,
        )
    except PROVIDER_ERROR_TYPES as exc:
        logger.error(
            "[strategic_signals] provider call failed: %s",
            provider_error_message(provider_for(cfg.model_id), exc),
        )
        raise
    bind_speaker_tags(output, context)
    synthesis = await _persist_synthesis(
        session_id=session_id,
        mode="live",
        status="completed",
        meeting_output=None,
        discovery_output=None,
        arbiter_output=output,
        model_ids={STRATEGIC_SIGNALS_SLUG: cfg.model_id},
    )

    # The signals that miss the panel are insights in their own right. Failing
    # to file them must not lose the cycle's panel update, which is already
    # persisted above.
    try:
        signal_rows = await sync_signal_insights(session_id, output)
    except Exception as exc:
        logger.error("[strategic_signals] could not sync signal insights (%s)", type(exc).__name__)
        signal_rows = {"created": [], "updated": []}

    return synthesis, signal_rows
