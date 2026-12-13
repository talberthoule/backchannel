"""Consolidated Analyst agent — single API call producing observations,
opportunities, and action items from one read of the transcript.

Replaces the three separate text agents (Observer, Opportunity Scout,
Action Tracker) with one structured call for ~60% cost reduction
and better cross-cutting insight quality.
"""

import json
import logging
import re
import uuid
from functools import lru_cache

from pydantic import BaseModel, Field, ValidationError, create_model, field_validator

from app.config import settings
from app.services.agents.activity import classify_error
from app.services.agents.prompts import CONSOLIDATED_ANALYST_BASE_PROMPT, DEFAULT_ANALYST_LENSES
from app.services.llm import generate_json
from app.services.agents.speaker_context import (
    build_speaker_aliases,
    format_speakers_list,
    resolve_speaker_reference,
)
from app.services.agents.insight_selection import LIVE_SELECTION, select_findings
from app.services.meeting_context import build_meeting_context_text, format_prompt_layers, should_match_offerings

logger = logging.getLogger(__name__)

# Map item_type to the agent_source name for backward-compatible exports
AGENT_SOURCE_BY_TYPE = {
    "question": "question_hunter",
    "observation": "observer",
    "opportunity": "opportunity_scout",
    "action_item": "action_tracker",
}

# Built-in item types with special pipeline behavior (question answer
# tracking, opportunity offering-matching). Lenses may also define custom
# item_type slugs, which flow through the pipeline as plain insights.
BUILTIN_TYPES = {"question", "observation", "opportunity", "action_item"}
VALID_TYPES = BUILTIN_TYPES  # legacy alias
TYPE_ORDER = ["question", "observation", "opportunity", "action_item"]

TYPE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,49}$")
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_]+")

LENS_SECTIONS_PLACEHOLDER = "{lens_sections}"


class _AnalystItem(BaseModel):
    item_type: str
    question: str
    rationale: str = ""
    source_context: str = ""
    speaker_id: str | None = None
    directive_source: str | None = None
    lens: str | None = None


class ConsolidatedAnalystItem(_AnalystItem):
    importance: int | None = None
    duplicate_of: str | None = None

    # Local endpoints sometimes return a label or a number in place of
    # optional metadata. Preserve the underlying finding in that case.
    @field_validator("importance", mode="before")
    @classmethod
    def valid_rank(cls, value):
        return int(value) if str(value) in {"1", "2", "3", "4", "5"} else None

    @field_validator("duplicate_of", mode="before")
    @classmethod
    def valid_reference(cls, value):
        return value if isinstance(value, str) else None


class ConsolidatedAnalystOutput(BaseModel):
    items: list[ConsolidatedAnalystItem]


class ImportedAnalystItem(_AnalystItem):
    answer_summary: str | None = None
    needs_followup: bool = False
    followup_question: str | None = None


@lru_cache(maxsize=32)
def _import_schema(types: tuple[str, ...]) -> type[BaseModel]:
    """Constrain generation to this meeting's lenses, including custom types.

    Keep per-item validation permissive for endpoints that ignore the schema.
    A disabled type should cost one finding, never the entire response.
    """
    item = create_model(
        "ImportedFinding",
        __base__=ImportedAnalystItem if "question" in types else _AnalystItem,
        item_type=(str, Field(json_schema_extra={"enum": list(types)})),
    )
    return create_model("ImportedAnalystOutput", items=(list[item], ...))


def _import_instructions(types: tuple[str, ...]) -> str:
    rules = [
        "Review the entire completed meeting, including the beginning and middle.",
        "Consider each enabled lens. Cover distinct supported topics in separate items.",
        "Skip unsupported lenses and combine restatements of the same fact.",
        "Use one item_type per item from " + ", ".join(types) + ".",
        "Put the finding itself in question for every type. Keep each field to one short sentence.",
        "Use a short excerpt as source_context. Omit optional fields that do not apply.",
    ]
    if "opportunity" in types:
        rules.append(
            "For opportunity, look for a concrete unmet need and a relevant next step. "
            "Include it only when supported. Do not invent a product or a sale."
        )
    if "question" in types:
        rules.append(
            "Frame open questions for follow-up. For answered questions include answer_summary. "
            "If an answer leaves a gap, set needs_followup to true and supply followup_question."
        )
    return "\n".join(rules)


def analyst_suppressed_types(meeting_type: str | None) -> set[str]:
    # Only scout opportunities when the specialist can enrich them (ALP-286).
    return set() if should_match_offerings(meeting_type) else {"opportunity"}


def _configured_types(config) -> set[str]:
    sub_types = getattr(config, "sub_types", "")
    if sub_types:
        return {t.strip() for t in sub_types.split(",") if t.strip()}
    enabled = {"question"}
    if settings.AGENT_OBSERVER_ENABLED:
        enabled.add("observation")
    if settings.AGENT_OPPORTUNITY_SCOUT_ENABLED:
        enabled.add("opportunity")
    if settings.AGENT_ACTION_TRACKER_ENABLED:
        enabled.add("action_item")
    return enabled


def _configured_lenses(config) -> list | None:
    raw = getattr(config, "lenses", "") or ""
    if raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            logger.warning("Invalid consolidated analyst lenses, using defaults")
    return None


def normalize_type_slug(raw: object) -> str:
    """Coerce arbitrary text into an item_type slug ('' if nothing usable)."""
    slug = _SLUG_CLEAN_RE.sub("_", str(raw or "").strip().lower()).strip("_")[:50]
    return slug if TYPE_SLUG_RE.match(slug) else ""


def _lens_item_type(lens: dict) -> str:
    """The insight type a lens's findings surface as; defaults to observation."""
    return normalize_type_slug(lens.get("item_type")) or "observation"


def active_lenses(lenses: list) -> list[dict]:
    """Filter a lens config list down to enabled lenses with usable prompts."""
    result = []
    for lens in lenses or []:
        if not isinstance(lens, dict):
            continue
        if not lens.get("enabled", True):
            continue
        if not str(lens.get("prompt") or "").strip():
            continue
        result.append(lens)
    return result


def compose_lens_sections(lenses: list[dict]) -> str:
    """Render lens configs into numbered prompt sections."""
    sections = []
    for idx, lens in enumerate(lenses, 1):
        label = str(lens.get("label") or f"Lens {idx}").strip()
        body = str(lens.get("prompt") or "").strip()
        itype = _lens_item_type(lens)
        key = str(lens.get("key") or "").strip() or itype
        sections.append(
            f"## Lens {idx}: {label}\n{body}\n\n"
            f'Tag every finding from this lens with "item_type": "{itype}" and "lens": "{key}".'
        )
    return "\n\n".join(sections)

SPEAKER_ATTRIBUTION_APPENDIX = """

## Speaker Attribution Requirements
- Transcript lines are tagged with a participant tag, like `[S3]: ...`. Participants binds each tag to a name, a side (`team` or `external`) and a role.
- Treat `team` speakers as internal voices from the user's organization.
- Treat `external` speakers as outside the internal team. Use Meeting Context to decide whether they are a client, vendor, partner, candidate, or other participant.
- Do not treat external speaker statements as client evidence unless the Meeting Context or transcript supports that interpretation.
- Return a `speaker_id` field on each JSON item. Use the participant tag exactly as Participants spells it, for example "S2", or null if unclear.
- Never write a participant tag in text a person reads. In the insight, the rationale and the source context, always use the participant's name from Participants. Do not invent Speaker numbers or combined labels like "Speaker 1/Mark".
"""


def _normalize_speaker_id(
    raw: object,
    valid_speaker_ids: set[str],
    aliases: dict[str, str] | None = None,
) -> str | None:
    """Return a known speaker UUID string, or None for invalid model output.

    Accepts a participant tag or a raw UUID. Both, deliberately: a user who
    customized this prompt before aliases existed still asks for UUIDs, and
    that prompt has to keep working (ALP-282).
    """
    return resolve_speaker_reference(raw, aliases, valid_speaker_ids)


class ConsolidatedAnalystAgent:
    """Produce findings across the active lenses in one structured call."""

    def __init__(
        self,
        enabled_types: set[str] | None = None,
        model_override: str | None = None,
        prompt_override: str | None = None,
        meeting_context_text: str | None = None,
        lenses: list[dict] | None = None,
        session_id: uuid.UUID | None = None,
        suppressed_types: set[str] | None = None,
    ):
        self._model = settings.REFINEMENT_MODEL if model_override is None else model_override
        prompt_template = prompt_override or CONSOLIDATED_ANALYST_BASE_PROMPT

        # Kept so the lens set can be recomposed when the meeting type changes
        # mid-call and a lens becomes (in)applicable.
        self._configured_lenses = lenses
        self._configured_types = enabled_types
        self._suppressed_types = set(suppressed_types or ())
        self._uses_lens_sections = LENS_SECTIONS_PLACEHOLDER in prompt_template
        self._compose_lenses()

        if "## Speaker Attribution Requirements" not in prompt_template:
            prompt_template = f"{prompt_template.rstrip()}{SPEAKER_ATTRIBUTION_APPENDIX}"
        self._prompt_template = prompt_template
        self.meeting_context_text = meeting_context_text or build_meeting_context_text()
        self._session_id = session_id
        self.last_outcome: dict | None = None

    @classmethod
    def from_config(cls, config, *, session_id: uuid.UUID, meeting_context_text: str, meeting_type: str | None):
        """Use the same lens selection for live calls and explicit Analyze requests."""
        return cls(
            enabled_types=_configured_types(config) or None,
            model_override=getattr(config, "model_id", ""),
            prompt_override=getattr(config, "prompt", "") or None,
            meeting_context_text=meeting_context_text,
            lenses=_configured_lenses(config),
            session_id=session_id,
            suppressed_types=analyst_suppressed_types(meeting_type),
        )

    def _compose_lenses(self):
        """(Re)build the lens sections and enabled types from the stored config.

        Suppressed item types are dropped here rather than filtered from the
        output, so a suppressed lens costs no prompt tokens at all.
        """
        lenses = self._configured_lenses
        enabled_types = self._configured_types

        self._lens_sections = ""
        self._item_type_values = "|".join(TYPE_ORDER)
        # Lens provenance lookups: key -> {label, item_type}, plus the first
        # lens label per item_type as an attribution fallback.
        self._lens_by_key: dict[str, dict] = {}
        self._label_by_type: dict[str, str] = {}
        if self._uses_lens_sections:
            if lenses is None:
                # No lens config stored yet: fall back to the defaults, honoring
                # the legacy sub_types selection when one was provided.
                lenses = [dict(l) for l in DEFAULT_ANALYST_LENSES]
                if enabled_types:
                    lenses = [l for l in lenses if l["item_type"] in enabled_types]
            lens_list = [
                lens for lens in active_lenses(lenses)
                if _lens_item_type(lens) not in self._suppressed_types
            ]
            self._lens_sections = compose_lens_sections(lens_list)
            lens_types = []
            for lens in lens_list:
                itype = _lens_item_type(lens)
                key = str(lens.get("key") or "").strip() or itype
                label = str(lens.get("label") or "").strip()
                self._lens_by_key[key] = {"label": label, "item_type": itype}
                self._label_by_type.setdefault(itype, label)
                if itype not in lens_types:
                    lens_types.append(itype)
            self.enabled_types = set(lens_types)
            self._item_type_values = "|".join(lens_types) or "observation"
            self.lens_count = len(lens_list)
        else:
            # Legacy monolithic prompt (custom prompt from before configurable
            # lenses): run it as-is and filter output by the sub_types config.
            # The prompt cannot be trimmed, but suppressed output is dropped.
            self.enabled_types = set(enabled_types or VALID_TYPES) - self._suppressed_types
            self._item_type_values = "|".join(t for t in TYPE_ORDER if t in self.enabled_types)
            # No lens sections in a legacy prompt; the enabled types are the
            # closest analog for the live activity summary.
            self.lens_count = len(self.enabled_types)

    def set_suppressed_types(self, suppressed_types: set[str] | None):
        """Apply a mid-call change to which item types this agent may produce."""
        updated = set(suppressed_types or ())
        if updated == self._suppressed_types:
            return
        self._suppressed_types = updated
        self._compose_lenses()

    async def run_cycle(
        self,
        transcript_window: str,
        directives: list[str],
        doc_summaries: str,
        speakers: list[dict],
        active_questions: list[dict] | None = None,
        board_notes: list[dict] | None = None,
        *,
        imported: bool = False,
    ) -> list[dict]:
        """Execute one analysis cycle. Returns list of insight dicts with item_type and agent_source."""
        directives_text = "\n".join(f"- {d}" for d in directives) if directives else "(No directives set)"
        # Derived from the same ordered roster the transcript window was
        # rendered against, so the legend and the lines agree without
        # anything being stored or passed between them.
        aliases = build_speaker_aliases(speakers)
        speakers_text = format_speakers_list(speakers, aliases)
        valid_speaker_ids = {str(s["id"]) for s in speakers if s.get("id")}
        board: dict[str, str] = {}

        def label(text: str) -> str:
            if imported:
                return ""
            key = f"B{len(board) + 1}"
            board[key] = text
            return f" ({key})"

        if active_questions:
            aq_text = "\n".join(f'- "{q["question"]}"{label(q["question"])}' for q in active_questions)
        else:
            aq_text = "(No questions suggested yet)"
        # Everything else already on the board rides in the same placeholder,
        # so installs whose stored prompt predates the heading change still get
        # the full context. Stubbed and capped upstream (_MAX_BOARD_STUBS).
        if board_notes:
            notes_text = "\n".join(
                f'- [{note.get("item_type") or "insight"}] {note.get("text") or ""}'
                f'{label(note.get("text") or "")}'
                for note in board_notes
            )
            aq_text += (
                "\n\nOther insights already captured this call (do not restate"
                " any of these in any wording; only add what is genuinely"
                " new):\n" + notes_text
            )

        # Instructions go out as instructions; the user turn is this cycle's
        # data. About half of every call is byte-identical to the last one,
        # and that half is now a prefix a cache can share (ALP-285).
        system, prompt = format_prompt_layers(
            self._prompt_template,
            self.meeting_context_text,
            transcript_window=transcript_window,
            directives_text=directives_text,
            document_summaries=doc_summaries or "(No documents uploaded)",
            speakers_text=speakers_text,
            active_questions=aq_text,
            lens_sections=self._lens_sections,
            item_type_values=self._item_type_values,
        )

        schema = ConsolidatedAnalystOutput
        if imported:
            types = tuple(sorted(self.enabled_types))
            schema = _import_schema(types)
            prompt += "\n\n## Completed meeting review\n" + _import_instructions(types)
        else:
            system = (system or "").replace(
                "Return 0-3 items per lens.", "Rank findings across lenses."
            ) + LIVE_SELECTION
        try:
            output = await generate_json(
                self._model,
                prompt,
                schema,
                session_id=self._session_id,
                source="analyze" if imported else "consolidated_analyst",
                system=system,
            )
        except Exception as e:
            if imported:
                # Never mark an import complete on a provider or validation failure.
                raise
            logger.error(f"[consolidated_analyst] API call failed: {e}")
            if isinstance(e, (json.JSONDecodeError, ValidationError)):
                self.last_outcome = {
                    "kind": "parse_failed",
                    "detail": f"The structured reply was not usable: {e}",
                    "items": 0,
                }
            else:
                self.last_outcome = {
                    "kind": "error",
                    "error": classify_error(e, self._model),
                }
            return []

        live_only = {"importance", "duplicate_of"} if imported else None
        raw_items = [item.model_dump(exclude_unset=True, exclude=live_only) for item in output.items]
        # Keep F numbers stable even when a prior item fails validation.
        if not imported:
            for position, item in enumerate(raw_items, 1):
                item["_position"] = position
        items = self._parse_response(raw_items, valid_speaker_ids, aliases)
        logger.info(f"[consolidated_analyst] parsed {len(items)} items from response")

        # Filter to enabled types, tag with agent_source, and attach the
        # producing lens's label for dynamic display downstream.
        results = []
        for item in items:
            itype = item.get("item_type")
            if itype not in self.enabled_types:
                logger.warning(
                    "[consolidated_analyst] dropped item: item_type=%r is not enabled",
                    itype,
                )
                continue
            item["agent_source"] = AGENT_SOURCE_BY_TYPE.get(itype, "consolidated_analyst")
            item["lens_label"] = self._resolve_lens_label(item.pop("lens", None), itype)
            results.append(item)

        deduped = unselected = 0
        if not imported:
            results, deduped, unselected = select_findings(results, board)
        if results:
            self.last_outcome = {
                "kind": "insights",
                "detail": f"{len(results)} usable insight{'s' if len(results) != 1 else ''}",
                "items": len(results),
                "deduped": deduped,
                "unselected": unselected,
            }
        elif deduped:
            self.last_outcome = {
                "kind": "all_deduped",
                "detail": "All findings already appeared on the board",
                "items": 0,
                "deduped": deduped,
            }
        elif not raw_items:
            self.last_outcome = {
                "kind": "no_findings",
                "detail": "The model found nothing to surface.",
                "items": 0,
            }
        else:
            invalid = len(raw_items) - len(items)
            disabled = len(items)
            drops = []
            if invalid:
                drops.append(
                    f"{invalid} failed validation"
                )
            if disabled:
                drops.append(
                    f"{disabled} disabled type{'s' if disabled != 1 else ''}"
                )
            self.last_outcome = {
                "kind": "all_filtered",
                "detail": (
                    f"{len(raw_items)} structured item"
                    f"{'s' if len(raw_items) != 1 else ''} yielded 0 usable items: "
                    + ", ".join(drops)
                ),
                "items": 0,
            }
        return results

    def _resolve_lens_label(self, raw_lens: object, item_type: str) -> str:
        """Best-effort mapping of a finding back to the lens that produced it."""
        if isinstance(raw_lens, str):
            info = self._lens_by_key.get(raw_lens.strip())
            if info and info["item_type"] == item_type:
                return info["label"]
        return self._label_by_type.get(item_type, "")

    def _parse_response(
        self,
        items: list[object],
        valid_speaker_ids: set[str] | None = None,
        aliases: dict[str, str] | None = None,
    ) -> list[dict]:
        """Normalize schema-validated model items for the insight pipeline."""
        valid_speaker_ids = valid_speaker_ids or set()
        valid = []
        for item in items:
            if not isinstance(item, dict):
                logger.warning(
                    "[consolidated_analyst] dropped item: expected object "
                    "(entry_type=%s)",
                    type(item).__name__,
                )
                continue
            question = item.get("question")
            if not isinstance(question, str) or not question.strip():
                logger.warning(
                    "[consolidated_analyst] dropped item: question=%r must be "
                    "a non-empty string",
                    question,
                )
                continue
            itype = normalize_type_slug(item.get("item_type", ""))
            if not itype:
                logger.warning(
                    "[consolidated_analyst] dropped item: item_type=%r cannot "
                    "be normalized to a slug",
                    item.get("item_type"),
                )
                continue
            item["item_type"] = itype
            item["speaker_id"] = _normalize_speaker_id(
                item.get("speaker_id"), valid_speaker_ids, aliases
            )
            valid.append(item)

        return valid
