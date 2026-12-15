"""ALP-157: the features that borrow an agent row's model.

Post-import Analyze and speaker context enhancement used to pin
settings.REFINEMENT_MODEL, so Privacy First refused them with nothing the user
could change. They now read the model from the agent row that already owns that
kind of work, which makes the choice visible, selectable, and judged by
destination like every other agent model.
"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.services.briefing_synthesis import agent_model_id
from app.services.llm import generate_text
from app.services.privacy import LocalOnlyModeError, privacy_impact

ON_PREM_MODEL = "endpoint:lm-studio:antares-1b"


def _row(model_id: str, enabled: bool = True):
    return SimpleNamespace(slug="whatever", model_id=model_id, enabled=enabled)


class AgentModelIdTests(unittest.IsolatedAsyncioTestCase):
    async def _resolve(self, configs, slug="synthesizer"):
        with patch(
            "app.services.briefing_synthesis.load_agent_configs",
            new=AsyncMock(return_value=configs),
        ):
            return await agent_model_id(slug)

    async def test_returns_the_configured_row_model(self):
        self.assertEqual(
            ON_PREM_MODEL,
            await self._resolve({"synthesizer": _row(ON_PREM_MODEL)}),
        )

    async def test_missing_row_is_unselected(self):
        self.assertEqual("", await self._resolve({}))

    async def test_blank_model_stays_unselected(self):
        self.assertEqual("", await self._resolve({"synthesizer": _row("")}))

    async def test_a_disabled_agent_still_supplies_its_model(self):
        """Only model_id is borrowed.

        These features are user-initiated buttons, so turning the interval
        agent off must not silently break them.
        """
        self.assertEqual(
            ON_PREM_MODEL,
            await self._resolve({"synthesizer": _row(ON_PREM_MODEL, enabled=False)}),
        )


class SpeakerContextEnhancerModelTests(unittest.IsolatedAsyncioTestCase):
    """Enhance Insights runs whatever the synthesizer row is set to."""

    async def _run_batch_with(self, resolved_model):
        from app.services.speaker_context_enhancer import run_speaker_context_batch

        question_id = uuid4()
        question = SimpleNamespace(
            id=question_id,
            item_type="observation",
            question="Assigned insight",
            rationale="Reason",
            source_context="Evidence",
            speaker_id=None,
            speaker=None,
            dismissed=False,
            answered=False,
            answer_summary="",
            enhanced=False,
            agent_source="general",
            speaker_mapping_revision_id=None,
        )
        session = SimpleNamespace(meeting_type="general", meeting_context="")
        speaker = SimpleNamespace(
            id=uuid4(),
            name="Participant",
            role="",
            speaker_type="external",
            display_name="",
            display_name_enabled=False,
        )
        load_db = SimpleNamespace(
            get=AsyncMock(return_value=session),
            execute=AsyncMock(
                side_effect=[
                    _ListResult([speaker]),
                    _ListResult([question]),
                    _ListResult([]),
                ]
            ),
        )
        apply_db = SimpleNamespace(execute=AsyncMock(return_value=_ListResult([question])))

        with (
            patch(
                "app.services.speaker_context_enhancer.async_session",
                return_value=_AsyncContext(load_db),
            ),
            patch(
                "app.services.speaker_context_enhancer.agent_model_id",
                new=AsyncMock(return_value=resolved_model),
            ) as resolve,
            patch(
                "app.services.speaker_context_enhancer.generate_text",
                new=AsyncMock(return_value="[]"),
            ) as generate,
            patch(
                "app.services.speaker_context_enhancer._apply_operations_in_db",
                new=AsyncMock(return_value=[]),
            ),
        ):
            await run_speaker_context_batch(uuid4(), [question_id], uuid4(), apply_db)

        return resolve, generate

    async def test_uses_the_synthesizer_rows_model(self):
        resolve, generate = await self._run_batch_with(ON_PREM_MODEL)

        self.assertEqual(ON_PREM_MODEL, generate.await_args.args[0])
        self.assertEqual("synthesizer", resolve.await_args.args[0])
        self.assertEqual(1, len(resolve.await_args.args))

    async def test_unselected_model_reaches_the_shared_guard(self):
        _, generate = await self._run_batch_with("")

        self.assertEqual("", generate.await_args.args[0])


class AnalyzeModelTests(unittest.IsolatedAsyncioTestCase):
    """Post-import Analyze runs whatever the consolidated analyst is set to."""

    async def _analyze_with(
        self, resolved_model, *, lenses=None, items=(), error=None,
        meeting_type="internal_checkin", specialist=None, match_error=None,
    ):
        from app.routers.analyze import analyze_transcript

        self.session = SimpleNamespace(
            state="imported", started_at=None, ended_at=None, meeting_type=meeting_type
        )
        self.speaker = SimpleNamespace(
            id=uuid4(), name="Alex", role="", speaker_type="team",
            display_name="", display_name_enabled=False,
        )
        self.rows = []
        def commit():
            for row in self.rows:
                row.id = uuid4()

        db = SimpleNamespace(
            get=AsyncMock(return_value=self.session),
            execute=AsyncMock(side_effect=[
                _ListResult([SimpleNamespace(text="They mentioned a renewal.", speaker_id=self.speaker.id)]),
                _ListResult(["Check deadlines"]),
                _ListResult([self.speaker]),
            ]),
            add_all=self.rows.extend,
            commit=AsyncMock(side_effect=commit),
        )
        config = _row(resolved_model, enabled=False)
        config.lenses = json.dumps(lenses) if lenses is not None else ""

        async def reply(model_id, prompt, schema, **kwargs):
            if error:
                raise error
            return schema(items=list(items))

        configs = {"consolidated_analyst": config, "opportunity_specialist": specialist}
        self.session_id = uuid4()
        with (
            patch("app.routers.analyze.load_agent_configs", return_value=configs) as load,
            patch("app.services.agents.consolidated_analyst.generate_json", side_effect=reply) as generate,
            patch("app.routers.analyze.run_opportunity_specialist_cycle", side_effect=match_error) as match,
        ):
            self.result = await analyze_transcript(self.session_id, db)
        load.assert_awaited_once_with(self.session_id)
        self.match = match
        return generate.await_args

    async def test_sales_analysis_matches_only_new_opportunities_using_specialist_settings(self):
        first, second = uuid4(), uuid4()
        specialist = _row("endpoint:office:matcher")
        specialist.knowledge_source_ids = f"{first}, {second}"
        await self._analyze_with(ON_PREM_MODEL, meeting_type="client_sales", specialist=specialist, items=[
            dict(item_type="opportunity", question="Help with the migration"),
            dict(item_type="question", question="When does the contract expire?"),
        ])
        self.assertEqual(2, self.result["analyzed"])
        [opportunity] = [q for q in self.rows if q.item_type == "opportunity"]
        self.assertIsNotNone(opportunity.id)
        self.match.assert_awaited_once_with(
            self.session_id, model_override=specialist.model_id,
            knowledge_source_ids=[first, second], opportunity_ids=[opportunity.id],
        )

    async def test_specialist_respects_overrides_meeting_rules_and_empty_results(self):
        for kind, specialist, item_type in (
            ("client_sales", _row("off", enabled=False), "opportunity"),
            ("client_sales", _row(""), "opportunity"),
            ("internal_checkin", _row(ON_PREM_MODEL), "opportunity"),
            ("client_sales", _row(ON_PREM_MODEL), "question"),
        ):
            with self.subTest(kind=kind, item_type=item_type, specialist=specialist):
                await self._analyze_with(ON_PREM_MODEL, meeting_type=kind, specialist=specialist,
                                         items=[dict(item_type=item_type, question="Migration help")])
                self.match.assert_not_awaited()

    async def test_failing_match_does_not_invalidate_completed_import(self):
        await self._analyze_with(
            ON_PREM_MODEL, meeting_type="customer_delivery", specialist=_row(ON_PREM_MODEL),
            items=[dict(item_type="opportunity", question="Plan a migration")],
            match_error=RuntimeError("no catalog"),
        )
        self.match.assert_awaited_once()
        self.assertEqual("completed", self.session.state)
        self.assertEqual(1, self.result["analyzed"])

    async def test_uses_the_consolidated_analyst_rows_model(self):
        call = await self._analyze_with(ON_PREM_MODEL)
        self.assertEqual(ON_PREM_MODEL, call.args[0])
        self.assertEqual("analyze", call.kwargs["source"])

    async def test_import_contract_changes_with_meeting_type_without_leaking_lenses(self):
        for meeting_type, expected in (
            ("client_sales", ["action_item", "observation", "opportunity", "question"]),
            ("internal_checkin", ["action_item", "observation", "question"]),
            ("customer_delivery", ["action_item", "observation", "opportunity", "question"]),
        ):
            with self.subTest(meeting_type=meeting_type):
                call = await self._analyze_with(ON_PREM_MODEL, meeting_type=meeting_type)
                schema = call.args[2].model_json_schema()
                fields = schema["$defs"]["ImportedFinding"]["properties"]
                self.assertEqual(expected, fields["item_type"]["enum"])
                self.assertIn("answer_summary", fields)
                self.assertNotIn("importance", fields)
                self.assertNotIn("duplicate_of", fields)
                self.assertIn("distinct supported topics", call.args[1])
                self.assertEqual("opportunity" in expected, "unmet need" in call.args[1])

    async def test_unselected_model_reaches_the_shared_guard(self):
        call = await self._analyze_with("")
        self.assertEqual("", call.args[0])

    async def test_import_uses_active_lenses_and_meeting_rules(self):
        call = await self._analyze_with(ON_PREM_MODEL, lenses=[
            dict(key="expiry", label="Renewal risk", item_type="risk", prompt="Look for expiry dates"),
            dict(item_type="action_item", prompt="Disabled task", enabled=False),
            dict(item_type="opportunity", prompt="Find upsells"),
        ], items=[
            dict(item_type="risk", lens="expiry", question="Ask S1 about the deadline", speaker_id="S1"),
            dict(item_type="action_item", question="Schedule review"),
            dict(item_type="opportunity", question="Offer help"),
        ])
        prompt = call.kwargs["system"] + call.args[1]
        self.assertIn("Look for expiry dates", prompt)
        self.assertIn("Check deadlines", prompt)
        self.assertIn("[S1]: They mentioned a renewal.", prompt)
        self.assertNotIn("Disabled task", prompt)
        self.assertNotIn("Find upsells", prompt)
        fields = call.args[2].model_json_schema()["$defs"]["ImportedFinding"]["properties"]
        self.assertEqual(["risk"], fields["item_type"]["enum"])
        self.assertNotIn("answer_summary", fields)
        self.assertEqual(1, self.result["analyzed"])
        [risk] = self.rows
        self.assertEqual("Ask Alex about the deadline", risk.question)
        self.assertEqual(("risk", "Renewal risk", "consolidated_analyst", self.speaker.id),
                         (risk.item_type, risk.lens_label, risk.agent_source, risk.speaker_id))

    async def test_answer_and_followup_share_provenance(self):
        await self._analyze_with(ON_PREM_MODEL, items=[
            dict(item_type="question", question="When?", answer_summary="Next week",
                 needs_followup=True, followup_question="Which day?"),
        ])
        self.assertEqual(2, self.result["analyzed"])
        answered, followup = self.rows
        self.assertTrue(answered.answered)
        self.assertEqual("Next week", answered.answer_summary)
        self.assertEqual("Which day?", followup.question)
        self.assertEqual("question_hunter", followup.agent_source)
        self.assertTrue(answered.lens_label)
        self.assertEqual(answered.lens_label, followup.lens_label)
        self.assertEqual("completed", self.session.state)

    async def test_failed_analysis_does_not_complete_the_session(self):
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            await self._analyze_with(ON_PREM_MODEL, error=RuntimeError("unavailable"))
        self.assertEqual("imported", self.session.state)
        self.assertFalse(self.rows)


class RefusalMessageTests(unittest.IsolatedAsyncioTestCase):
    """A refusal names the model and the feature, not just that something is off."""

    def _refuse_everything(self):
        for name, value in (("is_local_only", True), ("allows_local_only", False)):
            patcher = patch(f"app.services.llm.{name}", new=AsyncMock(return_value=value))
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_message_names_the_model_and_the_calling_feature(self):
        self._refuse_everything()

        with self.assertRaises(LocalOnlyModeError) as ctx:
            await generate_text(
                "gemini-3.5-flash", "prompt", source="speaker_context_enhancer"
            )

        message = str(ctx.exception)
        self.assertIn("gemini-3.5-flash", message)
        self.assertIn("speaker_context_enhancer", message)
        self.assertIn("Assign a self-hosted model", message)
        self.assertEqual("gemini-3.5-flash", ctx.exception.model_id)
        self.assertEqual("speaker_context_enhancer", ctx.exception.agent)

    async def test_an_unlabelled_caller_still_names_the_model(self):
        self._refuse_everything()

        with self.assertRaises(LocalOnlyModeError) as ctx:
            await generate_text("gemini-3.5-flash", "prompt")

        self.assertIn("gemini-3.5-flash", str(ctx.exception))


class PrivacyImpactHonestyTests(unittest.TestCase):
    """The panel must not promise what the runtime cannot do."""

    ON_PREM_TEXT = [{"id": ON_PREM_MODEL, "name": "antares-1b"}]

    def test_document_summarization_stays_disabled_with_a_local_text_model(self):
        """It calls the Gemini Files API, so no text model can substitute."""
        disabled = [i["feature"] for i in privacy_impact(self.ON_PREM_TEXT)["disabled"]]

        self.assertIn("Document upload & summarization", disabled)

    def test_document_summarization_is_disabled_with_no_local_text_model_too(self):
        disabled = [i["feature"] for i in privacy_impact()["disabled"]]

        self.assertIn("Document upload & summarization", disabled)

    def test_it_is_listed_exactly_once(self):
        disabled = [i["feature"] for i in privacy_impact(self.ON_PREM_TEXT)["disabled"]]

        self.assertEqual(1, disabled.count("Document upload & summarization"))

    def test_insight_enhancement_is_claimed_available_once_it_can_run(self):
        impact = privacy_impact(self.ON_PREM_TEXT)
        available = " ".join(i["feature"] for i in impact["available"])
        disabled = [i["feature"] for i in impact["disabled"]]

        self.assertIn("insight enhancement", available)
        self.assertNotIn("Insight enhancement", disabled)

    def test_insight_enhancement_and_analysis_stay_disabled_without_one(self):
        disabled = [i["feature"] for i in privacy_impact()["disabled"]]

        self.assertIn("Insight enhancement", disabled)
        self.assertIn("Post-import transcript analysis", disabled)


class _ListResult:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return self

    def all(self):
        return self._values


class _AsyncContext:
    def __init__(self, value):
        self._value = value

    async def __aenter__(self):
        return self._value

    async def __aexit__(self, *args):
        return False


if __name__ == "__main__":
    unittest.main()
