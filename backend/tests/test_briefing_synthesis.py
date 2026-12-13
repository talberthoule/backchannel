import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import llm
from app.services import briefing_synthesis
from app.services.briefing_synthesis import (
    BRIEF_ARBITER_SLUG,
    BriefArbiterOutput,
    BriefLensOutput,
    _build_context,
    _format_insights,
    _format_signal_history,
    _normalize_synthesis_owners,
    _question_dict,
    agent_config_enabled,
    _response_contract,
)
from app.services.llm import parse_json_response


class FakeGoogleClient:
    """Async genai.Client stand-in that fails the schema call once."""

    def __init__(self):
        self.calls = []
        self.models = self
        self.aio = SimpleNamespace(models=self)

    async def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            raise ValueError("schema rejected")
        return SimpleNamespace(
            parsed=None,
            text='{"top_outcomes":[{"title":"Outcome","summary":"Client confirmed priority."}]}',
            usage_metadata=None,
        )


class BriefingSynthesisTests(unittest.TestCase):
    def test_parse_json_response_handles_fenced_json(self):
        parsed = parse_json_response(
            """```json
{"top_outcomes":[{"title":"Outcome","summary":"Client confirmed priority."}],"arbiter_notes":"Both lenses agree."}
```""",
            BriefArbiterOutput,
        )

        self.assertEqual("Outcome", parsed.top_outcomes[0].title)
        self.assertEqual("Both lenses agree.", parsed.arbiter_notes)

    def test_agent_config_enabled_requires_present_enabled_agent(self):
        self.assertFalse(agent_config_enabled({}, BRIEF_ARBITER_SLUG))
        self.assertFalse(agent_config_enabled({BRIEF_ARBITER_SLUG: MagicMock(enabled=False)}, BRIEF_ARBITER_SLUG))
        self.assertTrue(agent_config_enabled({BRIEF_ARBITER_SLUG: MagicMock(enabled=True)}, BRIEF_ARBITER_SLUG))

    def test_asked_insight_includes_query_response_and_full_state(self):
        insight_id = uuid.uuid4()
        item = SimpleNamespace(
            id=insight_id,
            item_type="asked",
            question="What did they say about timing?",
            rationale="Operator asked during the call",
            source_context="Recent transcript",
            answered=True,
            answer_summary="They need a decision by Friday.",
            needs_followup=True,
            followup_question="Who owns the decision?",
            offering_match="Delivery acceleration",
            vote=2,
            agent_source="live_chat",
        )

        rendered = json.loads(_format_insights([_question_dict(item)]))

        self.assertFalse(rendered["truncated"])
        self.assertEqual(
            {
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
            },
            set(rendered["items"][0]),
        )
        asked = rendered["items"][0]
        self.assertEqual(str(insight_id), asked["id"])
        self.assertEqual("What did they say about timing?", asked["question"])
        self.assertEqual("They need a decision by Friday.", asked["answer_summary"])
        self.assertEqual("Who owns the decision?", asked["followup_question"])
        self.assertEqual(2, asked["vote"])

    def test_insight_and_history_budgets_keep_newest_and_mark_truncation(self):
        insights = [
            {
                "id": str(index),
                "item_type": "observation",
                "question": f"Insight {index}",
                "rationale": "x" * 160,
            }
            for index in range(3)
        ]
        insight_budget = len(_format_insights(insights[-2:], budget=10000))

        rendered_insights = _format_insights(insights, budget=insight_budget)
        insight_payload = json.loads(rendered_insights)

        self.assertLessEqual(len(rendered_insights), insight_budget)
        self.assertTrue(insight_payload["truncated"])
        self.assertEqual(["1", "2"], [item["id"] for item in insight_payload["items"]])
        self.assertNotIn('": ', rendered_insights)

        history = [
            {
                "section": "strategic_signals",
                "title": f"Signal {index}",
                "summary": "y" * 160,
                "last_seen": f"2026-07-30T10:0{index}:00+00:00",
                "count": index + 1,
            }
            for index in range(3)
        ]
        history_budget = len(_format_signal_history(history[-2:], budget=10000))

        rendered_history = _format_signal_history(history, budget=history_budget)
        history_payload = json.loads(rendered_history)

        self.assertLessEqual(len(rendered_history), history_budget)
        self.assertTrue(history_payload["truncated"])
        self.assertEqual(
            ["Signal 1", "Signal 2"],
            [item["title"] for item in history_payload["items"]],
        )
        self.assertNotIn('": ', rendered_history)

    def test_single_oversized_item_is_clipped_instead_of_blank(self):
        rendered_insight = _format_insights(
            [
                {
                    "id": "newest-insight",
                    "item_type": "observation",
                    "question": "Newest insight",
                    "source_context": "x" * 5000,
                }
            ],
            budget=500,
        )
        insight_payload = json.loads(rendered_insight)

        self.assertLessEqual(len(rendered_insight), 500)
        self.assertTrue(insight_payload["truncated"])
        self.assertEqual(1, len(insight_payload["items"]))
        self.assertEqual("newest-insight", insight_payload["items"][0]["id"])
        self.assertEqual("Newest insight", insight_payload["items"][0]["question"])
        self.assertTrue(insight_payload["items"][0]["source_context"].endswith("..."))

        rendered_history = _format_signal_history(
            [
                {
                    "section": "strategic_signals",
                    "title": "Newest signal",
                    "summary": "y" * 5000,
                    "last_seen": "2026-07-30T10:00:00+00:00",
                    "count": 1,
                }
            ],
            budget=400,
        )
        history_payload = json.loads(rendered_history)

        self.assertLessEqual(len(rendered_history), 400)
        self.assertTrue(history_payload["truncated"])
        self.assertEqual(1, len(history_payload["items"]))
        self.assertEqual("Newest signal", history_payload["items"][0]["title"])
        self.assertTrue(history_payload["items"][0]["summary"].endswith("..."))


class _ContextResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _ContextSession:
    def __init__(self, history):
        self.history = history

    async def get(self, model, session_id):
        del model, session_id
        return SimpleNamespace(
            meeting_type="general",
            meeting_context="Operator context",
            notes="",
        )

    async def execute(self, statement):
        del statement
        return _ContextResult(self.history)


class _ContextManager:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, exc_type, exc, traceback):
        del exc_type, exc, traceback


class _OwnerResult:
    def __init__(self, *, scalar=None, values=None):
        self.scalar = scalar
        self.values = values or []

    def scalar_one_or_none(self):
        return self.scalar

    def scalars(self):
        return self

    def all(self):
        return self.values


class _OwnerSession:
    def __init__(self, synthesis, speakers):
        self.closed = False
        self.execute = AsyncMock(side_effect=[
            _OwnerResult(scalar=synthesis),
            _OwnerResult(values=speakers),
        ])


class _OwnerSessionManager:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, exc_type, exc, traceback):
        del exc_type, exc, traceback
        self.db.closed = True


class _AttachedSpeaker:
    def __init__(self, db, speaker_id, name, display_name="", enabled=False):
        self._db = db
        self._values = {
            "id": speaker_id,
            "name": name,
            "role": "",
            "speaker_type": "external",
            "display_name": display_name,
            "display_name_enabled": enabled,
        }

    def __getattr__(self, name):
        if self._db.closed:
            raise AssertionError("speaker rows were accessed after the session closed")
        return self._values[name]


class _DetachedSynthesis(SimpleNamespace):
    def __init__(self, db, **values):
        self._db = db
        self._top_outcomes = values.pop("top_outcomes")
        super().__init__(**values)

    @property
    def top_outcomes(self):
        if not self._db.closed:
            raise AssertionError("synthesis was normalized before the session closed")
        return self._top_outcomes

    @top_outcomes.setter
    def top_outcomes(self, value):
        self._top_outcomes = value


class BriefingSynthesisAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target, value in (
            ("is_local_only", AsyncMock(return_value=False)),
            ("_resolve_key", AsyncMock(return_value="k")),
        ):
            patcher = patch.object(llm, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_generate_json_google_retries_with_json_contract(self):
        client = FakeGoogleClient()
        with (
            self.assertLogs(llm.logger, level="WARNING") as logs,
            patch.object(llm.genai, "Client", return_value=client),
            patch.object(llm, "record_token_usage", new=AsyncMock()),
        ):
            parsed = await llm.generate_json(
                "gemini-3.5-flash",
                "Base prompt",
                BriefLensOutput,
                schema_hint=_response_contract(BriefLensOutput),
            )

        self.assertEqual("Outcome", parsed.top_outcomes[0].title)
        self.assertEqual(2, len(client.calls))
        self.assertNotIn("schema rejected", "\n".join(logs.output))
        retry_prompt = client.calls[1]["contents"]
        self.assertIn("Required JSON Contract", retry_prompt)
        self.assertIn("top_outcomes", retry_prompt)

    async def test_generate_json_records_usage_for_its_source(self):
        usage = SimpleNamespace(prompt_token_count=4, candidates_token_count=1, total_token_count=5)
        response = SimpleNamespace(parsed=BriefLensOutput(), text="", usage_metadata=usage)
        client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(
            generate_content=AsyncMock(return_value=response),
        )))
        session_id = uuid.uuid4()
        with (
            patch.object(llm.genai, "Client", return_value=client),
            patch.object(llm, "record_token_usage", new=AsyncMock()) as record,
        ):
            await llm.generate_json(
                "gemini-3.5-flash",
                "Base prompt",
                BriefLensOutput,
                session_id=session_id,
                source="brief_meeting_lens",
            )
        record.assert_awaited_once_with(session_id, "brief_meeting_lens", "gemini-3.6-flash", usage)

    async def test_post_call_context_includes_live_signal_history(self):
        history = [
            {
                "section": "strategic_signals",
                "title": "Recurring signal",
                "summary": "Repeated three times",
                "last_seen": "2026-07-30T10:00:00+00:00",
                "count": 3,
            }
        ]
        db = _ContextSession(history)

        with patch.object(
            briefing_synthesis,
            "async_session",
            return_value=_ContextManager(db),
        ):
            context = await _build_context(
                uuid.uuid4(),
                mode="post_call",
                transcript_window="transcript",
                directives=[],
                doc_summaries="documents",
                speakers=[],
                active_questions=[],
            )

        self.assertIn("Live strategic signal history", context.insights_text)
        self.assertIn(
            "count means observed card occurrences, not completed cycles",
            context.insights_text,
        )
        self.assertIn("Recurring signal", context.insights_text)

    async def test_live_context_keeps_bounded_rich_insight_json(self):
        db = _ContextSession([])

        with patch.object(
            briefing_synthesis,
            "async_session",
            return_value=_ContextManager(db),
        ):
            context = await _build_context(
                uuid.uuid4(),
                mode="live",
                transcript_window="transcript",
                directives=[],
                doc_summaries="documents",
                speakers=[],
                active_questions=[
                    {
                        "id": "live-insight",
                        "item_type": "question",
                        "question": "What is the deadline?",
                        "source_context": "Client timing discussion",
                        "answered": False,
                        "needs_followup": True,
                    }
                ],
            )

        payload = json.loads(context.insights_text)
        self.assertFalse(payload["truncated"])
        self.assertEqual("live-insight", payload["items"][0]["id"])
        self.assertEqual(
            "Client timing discussion",
            payload["items"][0]["source_context"],
        )
        self.assertNotIn("Live strategic signal history", context.insights_text)

    async def test_get_synthesis_materializes_one_speaker_map_then_normalizes_detached_row(self):
        session_id = uuid.uuid4()
        mapped_id = uuid.uuid4()
        fallback_id = uuid.uuid4()
        db = _OwnerSession(None, [])
        synthesis = _DetachedSynthesis(
            db,
            top_outcomes=[
                {"title": "Mapped", "owner": str(mapped_id)},
                {"title": "Fallback", "owner": str(fallback_id)},
            ],
            client_objectives=[],
            top_opportunities=[],
            risks_blockers=[],
            action_plan=[],
            unresolved_discovery_questions=[],
            strategic_signals=[],
            signal_history=[],
            lens_meeting={},
            lens_discovery={},
        )
        speakers = [
            _AttachedSpeaker(db, mapped_id, "Speaker 1", "Maya Chen", True),
            _AttachedSpeaker(db, fallback_id, "Speaker 2", "Ignored", False),
        ]
        db.execute.side_effect = [
            _OwnerResult(scalar=synthesis),
            _OwnerResult(values=speakers),
        ]

        with patch.object(
            briefing_synthesis,
            "async_session",
            return_value=_OwnerSessionManager(db),
        ):
            result = await briefing_synthesis.get_session_synthesis(session_id)

        self.assertIs(synthesis, result)
        self.assertEqual(["Maya Chen", "Speaker 2"], [item["owner"] for item in result.top_outcomes])
        self.assertEqual(2, db.execute.await_count)


class PromptOwnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_drafts_and_arbiter_use_the_prompt_roster_without_sending_ids(self):
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        roster = [{"id": first, "name": "Kim"},
                  {"id": second, "name": "Ivo", "display_name_enabled": True, "display_name": "Ivy"}]
        db = _ContextSession([{"title": "Earlier signal", "owner": second}])
        configs = {
            slug: SimpleNamespace(enabled=True, model_id="local", prompt="")
            for slug in briefing_synthesis.BRIEF_AGENT_SLUGS
        }
        prompts = []

        async def generate(model, prompt, schema, **kwargs):
            prompts.append(prompt)
            # The list held by the caller can change while inference is running.
            if len(prompts) == 1:
                roster.reverse()
                roster[0]["display_name"] = "Changed"
            return schema(action_plan=[
                {"owner": " [s2] ", "rationale": "S2 agreed to book the test."},
                {"owner": "S1"}, {"owner": "S99"},
            ])

        with (
            patch.object(briefing_synthesis, "async_session", return_value=_ContextManager(db)),
            patch("app.services.privacy.is_local_only", AsyncMock(return_value=False)),
            patch.object(briefing_synthesis, "generate_json", side_effect=generate),
            patch.object(briefing_synthesis, "_persist_synthesis", new_callable=AsyncMock) as persist,
        ):
            await briefing_synthesis.run_session_synthesis(
                uuid.uuid4(), agent_configs=configs, transcript_window="[S2]: I will book the test.",
                speakers=roster, directives=[], doc_summaries="", active_questions=[],
            )
        self.assertEqual(len(prompts), 3)
        for name in ("meeting_output", "discovery_output", "arbiter_output"):
            items = persist.await_args.kwargs[name].action_plan
            self.assertEqual([second, first, ""], [item.owner for item in items])
            self.assertEqual(items[0].rationale, "Ivy agreed to book the test.")
        self.assertIn("S2 agreed to book the test.", prompts[-1])
        for prompt in prompts:
            self.assertNotIn(first, prompt)
            self.assertNotIn(second, prompt)


class BriefingOwnerNormalizationTests(unittest.TestCase):
    def test_card_attributions_are_literal_and_do_not_rewrite_evidence_or_product_codes(self):
        ctx = briefing_synthesis.SynthesisContext(
            meeting_context_text="", transcript_text="", directives_text="",
            document_summaries="", speakers_text="", insights_text="",
            owner_ids_by_tag={"s1": "a", "s2": "b", "s3": "c"},
            speaker_names_by_id={"a": r"Jo\1 [S2]", "b": "Lee", "c": "Pat"},
        )
        output = briefing_synthesis.BriefArbiterOutput(
            strategic_signals=[{
                "title": "[S1] raised a concern",
                "summary": "S2 confirmed AWS S3 reported a change. S3 will store files. S3 bucket, region-S3 and XS2 confirmed.",
                "rationale": "s3 approved and S2 selected. S99 refused. [S4] approved.",
                "owner": "S2",
                "evidence_refs": [{"quote": "S2 confirmed [S1]", "transcript_id": "S2"}],
            }])
        briefing_synthesis.bind_speaker_tags(output, ctx)
        item = output.strategic_signals[0]
        self.assertEqual(item.title, r"Jo\1 [S2] raised a concern")
        self.assertEqual(item.summary, "Lee confirmed AWS S3 reported a change. S3 will store files. S3 bucket, region-S3 and XS2 confirmed.")
        self.assertEqual(item.rationale, "Pat approved and Lee selected. S99 refused. [S4] approved.")
        self.assertEqual(item.owner, "b")
        self.assertEqual(item.evidence_refs[0].quote, "S2 confirmed [S1]")
        self.assertEqual(item.evidence_refs[0].transcript_id, "S2")
        self.assertNotIn("speaker_names_by_id", ctx.model_dump())
        self.assertNotIn("Jo", repr(ctx))

    def test_unbound_historical_tags_are_not_guessed_from_a_later_roster(self):
        for tag in ("S1", "s2", " [S3] "):
            self.assertEqual("", briefing_synthesis._normalize_owner(tag, {str(uuid.uuid4()): "Kim"}))
        for team in ("Operations", "S1 Support", "Research Team 2"):
            self.assertEqual(team, briefing_synthesis._normalize_owner(team, {}))

    def test_normalizer_covers_nested_outputs_without_exposing_unknown_ids(self):
        mapped_id = uuid.uuid4()
        unknown_id = uuid.uuid4()
        synthesis = SimpleNamespace(
            top_outcomes=[{"owner": str(mapped_id)}],
            client_objectives=[{"owner": " Product Team "}],
            top_opportunities=[],
            risks_blockers=[],
            action_plan=[],
            unresolved_discovery_questions=[],
            strategic_signals=[{"owner": str(unknown_id)}],
            signal_history=[{"item": {"owner": str(mapped_id)}}],
            lens_meeting={"top_outcomes": [{"owner": str(unknown_id)}]},
            lens_discovery={},
        )

        _normalize_synthesis_owners(synthesis, {str(mapped_id): "Maya Chen"})

        self.assertEqual("Maya Chen", synthesis.top_outcomes[0]["owner"])
        self.assertEqual("Product Team", synthesis.client_objectives[0]["owner"])
        self.assertEqual("", synthesis.strategic_signals[0]["owner"])
        self.assertEqual("Maya Chen", synthesis.signal_history[0]["item"]["owner"])
        self.assertEqual("", synthesis.lens_meeting["top_outcomes"][0]["owner"])


if __name__ == "__main__":
    unittest.main()
