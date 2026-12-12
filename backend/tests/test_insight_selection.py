import unittest
from unittest.mock import AsyncMock, patch

from app.services.agents.activity import saved_outcome
from app.services.agents.consolidated_analyst import ConsolidatedAnalystAgent, ConsolidatedAnalystOutput
from app.services.agents.insight_selection import select_findings, texts_similar
from scripts.insight_redundancy import measure


class SelectionTests(unittest.IsolatedAsyncioTestCase):
    async def cycle(self, items, **kwargs):
        agent = ConsolidatedAnalystAgent(enabled_types={"question", "observation", "action_item"})
        output = ConsolidatedAnalystOutput(items=[{"item_type": "question", **item} for item in items])
        with patch("app.services.agents.consolidated_analyst.generate_json", AsyncMock(return_value=output)) as m:
            results = await agent.run_cycle("Transcript", [], "", [], **kwargs)
        m.assert_awaited_once()
        return results, agent.last_outcome, m.call_args

    async def test_rank_after_semantic_selection_across_lenses(self):
        rows, outcome, call = await self.cycle([
            {"question": "Do we need stationery?", "importance": 1},
            {"question": "Is funding frozen?", "importance": 4, "duplicate_of": "B2"},
            {"question": "Do we have signoff?", "importance": 3},
            {"question": "Get approval", "importance": 5, "item_type": "action_item", "duplicate_of": "F3"},
            {"question": "Who is on call?", "importance": 4},
        ], active_questions=[{"question": "Who owns the account?"}],
            board_notes=[{"item_type": "observation", "text": "Budget is on hold"}])
        self.assertIn("Budget is on hold (B2)", call.args[1])
        self.assertIn("importance", call.kwargs["system"])
        self.assertEqual([r["question"] for r in rows], ["Get approval", "Who is on call?"])
        self.assertFalse({"importance", "duplicate_of", "_position"} & rows[0].keys())
        self.assertEqual(outcome["unselected"], 1)
        self.assertEqual(saved_outcome(outcome, produced=2, saved=1)["deduped"], 3)

    async def test_invalid_references_and_disabled_lenses_do_not_suppress(self):
        rows, _, _ = await self.cycle([
            {"question": "Missing lens", "item_type": "opportunity"},
            {"question": "Who owns deployment?", "duplicate_of": "B123"},
            {"question": "Who owns support?", "duplicate_of": "F1"},
            {"question": "Who covers the outage?", "duplicate_of": "F6"},
        ])
        self.assertEqual(len(rows), 3)

    async def test_malformed_optional_metadata_does_not_lose_a_cycle(self):
        rows, _, _ = await self.cycle([
            {"question": "What is due?", "importance": "urgent", "duplicate_of": 12},
            {"question": "How large is the backlog?", "importance": "2"},
            {"question": "Which work needs approval?", "importance": 5},
        ])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["question"], "Which work needs approval?")

    async def test_exact_match_after_resume_and_paraphrase(self):
        rows, outcome, _ = await self.cycle([
            {"question": "WHO owns   deployment?"},
            {"question": "Who runs the rollout?", "duplicate_of": "B1"},
        ], active_questions=[{"question": "Who owns deployment?"}])
        self.assertEqual(rows, [])
        self.assertEqual(outcome["kind"], "all_deduped")
        self.assertEqual(outcome["deduped"], 2)

    async def test_import_is_not_a_two_item_live_cycle(self):
        rows, _, call = await self.cycle([
            {"question": f"Action {i}"} for i in range(5)
        ], imported=True)
        self.assertNotIn("## Live selection", call.kwargs["system"])
        self.assertEqual(len(rows), 5)

    def test_distinct_owners_at_sentence_start(self):
        self.assertFalse(texts_similar(
            "Jane will share the internal cost breakdown with the delivery team on Monday",
            "Alex will share the internal cost breakdown with the delivery team on Monday",
        ))

    def test_changed_facts_survive_references_and_fallback(self):
        for old, new in [("50%", "55%"), ("approved", "rejected"), ("Monday", "Tuesday"),
                         ("June", "July"), ("Alex", "Jane"), ("free", "not free")]:
            template = "The customer confirmed {} for the first rollout of the updated integration."
            a, b = template.format(old), template.format(new)
            with self.subTest(old=old):
                self.assertFalse(texts_similar(a, b))
                rows, _, _ = select_findings([{"question": b, "duplicate_of": "B1"}], {"B1": a})
                self.assertEqual(len(rows), 1)


class MeasurementTests(unittest.TestCase):
    def test_cross_lens_redundancy_and_synthesizer_only_merges(self):
        rows = [
            {"question": "Shipping delay", "item_type": "opportunity"},
            {"question": "Shipping delay?", "enrichment_notes": "Dismissed by merge (repeat)"},
            {"question": "Revenue target", "enrichment_notes": "Dismissed by enhancement merge"},
            {"question": "the"},
        ]
        report = measure(rows)
        self.assertEqual(report["distinct_themes"], 3)
        self.assertEqual(report["redundancy_percent"], 25)
        self.assertEqual(report["opportunities"], 1)
        self.assertEqual(report["synthesizer_merges"], 1)
        self.assertEqual(measure([])["redundancy_percent"], 0)
        with self.assertRaises(ValueError):
            measure({"question": "wrong shape"})
