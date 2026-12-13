"""No endpoint, credentials or recordings needed for the fictional replay tests."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from scripts import library_pilot as pilot


class LibraryPilotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context, self.roster, self.windows, self.expected = pilot.load_meeting()

    def test_labels_identify_real_turns_and_action_owners(self):
        rows = {r.sequence: r for window in self.windows for r in window}
        self.assertEqual(len(rows), 40)
        self.assertEqual(len({row.id for row in rows.values()}), 40)
        self.assertEqual(len(self.windows), 10)
        self.assertEqual(len(self.expected["objection_turns"]), 5)
        for seq in self.expected["objection_turns"]:
            self.assertEqual(rows[seq].speaker.speaker_type, "external")
        for section in ("top_outcomes", "risks_blockers", "action_plan", "unresolved_discovery_questions"):
            for fact in self.expected[section]:
                self.assertTrue(fact["fact"] and fact["turns"])
                evidence = [rows[n] for n in fact["turns"]]
                if section == "action_plan":
                    self.assertIn(fact["owner"], {e.speaker.name for e in evidence})

    def test_an_assigned_id_can_be_wrong_and_extra_items_do_not_pass(self):
        window = self.windows[1]
        right = {"speaker_id": window[-1].speaker_id}
        wrong = {"speaker_id": window[0].speaker_id}
        for predictions in ([wrong], [right, right], [{"speaker_id": None}]):
            score = pilot.score_window(window, predictions, self.expected)
            self.assertTrue(score["correct_detection"])
            self.assertFalse(score["single_correct_speaker"])
        self.assertFalse(pilot.score_window(window, [], self.expected)["correct_detection"])
        self.assertFalse(pilot.score_window(self.windows[0], [wrong], self.expected)["correct_detection"])

    async def test_labeled_replies_round_trip_the_production_objection_parser(self):
        turns = set(self.expected["objection_turns"])
        queries = []
        aliases = pilot.speakers.build_speaker_aliases(self.roster)

        def answer(source, system, prompt, schema, hint=None):
            queries.append((source, (system or "") + prompt))
            if source != "objection_handler":
                return schema()
            window = self.windows[len(queries) - 1]
            return schema(items=[dict(question=r.text, speaker_id=aliases[r.speaker_id])
                                 for r in window if r.sequence in turns])

        output = StringIO()
        with patch.object(pilot, "local_generation", side_effect=answer), redirect_stdout(output):
            await pilot.run()
        decisions = [json.loads(line) for line in output.getvalue().splitlines()][:10]
        self.assertEqual(len(queries), 13)
        self.assertTrue(all(r["correct_detection"] for r in decisions))
        self.assertEqual(sum(r["single_correct_speaker"] is True for r in decisions), 5)
        for _, prompt in queries:
            self.assertNotIn("objection_turns", prompt)
            self.assertNotIn(self.expected["top_outcomes"][0]["fact"], prompt)

    async def test_a_filtered_reply_is_not_a_successful_neutral_decision(self):
        invalid = pilot.objection_handler.ObjectionHandlerOutput(items=[{"question": "   "}])
        with (patch.object(pilot, "local_generation", return_value=invalid),
              self.assertRaisesRegex(RuntimeError, "Objection trial 1 failed")):
            await pilot.run()

    def test_cannot_redirect_the_local_request_or_log_response_details(self):
        with (patch.dict(pilot.os.environ, {"LIBRARY_PILOT_PORT": "51505", "LIBRARY_PILOT_KEY": "fixture"}),
              patch.object(pilot, "HTTPConnection") as make_connection):
            reply = make_connection.return_value.getresponse.return_value
            reply.status = 307
            with self.assertRaisesRegex(RuntimeError, "^test returned HTTP 307$"):
                pilot.local_generation("test", None, "fictional", pilot.briefing.BriefLensOutput)
            make_connection.assert_called_once_with("127.0.0.1", 51505, timeout=300)
            make_connection.return_value.request.assert_called_once()
            make_connection.return_value.close.assert_called_once()
            reply.read.assert_not_called()

    def test_output_cutoff_cannot_be_counted_as_an_empty_response(self):
        with (patch.dict(pilot.os.environ, {"LIBRARY_PILOT_PORT": "51505", "LIBRARY_PILOT_KEY": "fixture"}),
              patch.object(pilot, "HTTPConnection") as make_connection):
            reply = make_connection.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps(dict(
                choices=[dict(finish_reason="length")],
                usage=dict(prompt_tokens=2000, completion_tokens=8192),
            ))
            output = StringIO()
            with redirect_stdout(output), self.assertRaisesRegex(RuntimeError, "^Incomplete test response$"):
                pilot.local_generation("test", None, "fictional", pilot.briefing.BriefLensOutput, repeat=True)
            make_connection.assert_called_once()
            self.assertEqual(json.loads(output.getvalue()), dict(
                source="test", attempt="first", error="length", input_tokens=2000, output_tokens=8192,
            ))

    async def test_all_sources_receive_fixed_inputs_without_labels(self):
        calls = []

        def answer(source, system, prompt, schema, hint=None):
            calls.append((source, (system or "") + prompt))
            return schema(items=[]) if "items" in schema.model_fields else schema()

        with patch.object(pilot, "local_generation", side_effect=answer), redirect_stdout(StringIO()):
            await pilot.run(scope="all")
            first, calls = calls, []
            await pilot.run(scope="all")
        self.assertEqual(first, calls)
        self.assertEqual([name for name, _ in calls], ["objection_handler"] * 10 + [
            "consolidated_analyst", "synthesizer", "strategic_signals",
            "brief_meeting_lens", "brief_discovery_lens", "brief_arbiter",
        ])
        for _, prompt in calls:
            self.assertNotIn("objection_turns", prompt)
            self.assertNotIn(self.expected["action_plan"][0]["fact"], prompt)
        for _, prompt in calls[10:13]:
            self.assertIn(self.windows[-1][-1].text, prompt)
            self.assertNotIn(self.windows[0][0].text, prompt)
        self.assertIn(self.windows[0][1].text, calls[11][1])

    def test_assignment_and_per_item_correctness_are_independent_of_detection(self):
        positive = self.windows[1]
        items = [{"speaker_id": row.speaker_id} for row in positive]
        score = pilot.score_window(positive, items, self.expected)
        self.assertEqual((score["assigned"], score["correct_ids"]), (4, 2))
        self.assertFalse(score["single_correct_speaker"])
        self.assertIsNone(pilot.score_window(self.windows[0], items, self.expected)["correct_ids"])

    def test_scrub_precedes_dedup_and_only_counts_surviving_tags(self):
        aliases = pilot.speakers.build_speaker_aliases(self.roster)
        person = self.roster[0]
        tag = aliases[person["id"]]
        items = [{"question": f"Ask {tag} about the inspection", "rationale": "Ask S99."},
                 {"question": f"Ask {person['name']} about the inspection"},
                 {"question": "What will the expansion cost?"}]
        self.assertEqual(pilot.insight_counts(items, self.roster, aliases),
                         dict(duplicates=1, retained=2, raw_tags=2, retained_tags=1))
        self.assertIn(tag, items[0]["question"])

    def test_check_only_the_supplied_identifier_format_and_its_own_quote(self):
        row, other = self.windows[0][:2]
        for key, wrong in [(row.id, "1"), ("1", row.id)]:
            refs = [
                dict(transcript_id=f"[{key}]", quote="WE   ARE HERE"),
                dict(transcript_id=key, quote=other.text),
                dict(transcript_id=key),
                dict(transcript_id=wrong, quote=row.text),
                dict(id=key, type="transcript", quote=row.text),
                dict(id=key, type="insight", insight_id="1"),
            ]
            checks = pilot.check_references(pilot.briefing.BriefItem(evidence_refs=refs), {key: row})
            self.assertEqual([c["turn"] for c in checks], [1, 1, 1, None, 1, None])
            self.assertEqual([c["literal_quote"] for c in checks], [True, False, None, None, True, None])
            self.assertEqual([c["reference"] for c in checks][-3:], ["unknown", "found", "missing"])
        self.assertEqual(pilot.check_references(pilot.briefing.BriefItem(), {}), [])

    def test_placeholder_in_transcript_id_does_not_hide_a_bad_general_id(self):
        first, second = self.windows[0][:2]
        item = pilot.briefing.BriefItem(evidence_refs=[
            dict(type="transcript", transcript_id="transcript line number in brackets",
                 id="[2]", quote=first.text),
            dict(type="transcript", transcript_id="[1]", id="[2]", quote=second.text),
            dict(type="document", id="[1]", quote=first.text),
            dict(type="transcript", id="[1]", quote="missing quote"),
        ])
        alt, conflict, document, invented = pilot.check_references(item, {"1": first, "2": second})
        self.assertIsNone(alt["transcript_id_turn"])
        self.assertEqual(alt["general_id_turn"], 2)
        self.assertEqual(alt["quote_turns"], [1])
        self.assertFalse(alt["literal_quote"])
        self.assertEqual(conflict["turn"], 1)
        self.assertEqual(conflict["general_id_turn"], 2)
        self.assertFalse(conflict["literal_quote"])
        self.assertIsNone(document["turn"])
        self.assertEqual(invented["quote_turns"], [])
        self.assertFalse(invented["literal_quote"])

    def test_repeated_body_is_frozen_and_first_result_is_retained(self):
        def result(note):
            return json.dumps(dict(
                choices=[dict(finish_reason="stop", message=dict(content=json.dumps(dict(notes=note))))],
                usage=dict(prompt_tokens=100, completion_tokens=7),
            )).encode()

        output = StringIO()
        with (patch.dict(pilot.os.environ, {"LIBRARY_PILOT_PORT": "51505", "LIBRARY_PILOT_KEY": "secret"}),
              patch.object(pilot, "HTTPConnection") as make, redirect_stdout(output)):
            conn = make.return_value
            reply = conn.getresponse.return_value
            reply.status = 200
            reply.read.side_effect = [result("first draft"), result("changed draft")]
            value = pilot.local_generation("test", None, "fictional", pilot.briefing.BriefLensOutput,
                                           repeat=True)
            first, second = conn.request.call_args_list
            self.assertEqual(first, second)
            self.assertEqual(conn.close.call_count, 2)
        self.assertEqual(value.notes, "first draft")
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([r["attempt"] for r in records[:2]], ["first", "repeat"])
        self.assertFalse(records[2]["same_output"])
        self.assertNotIn("secret", output.getvalue())
        self.assertNotIn("draft", output.getvalue())

    def test_missing_usage_cannot_silently_become_zero_tokens(self):
        for usage in (None, {}, {"prompt_tokens": 4}, {"prompt_tokens": True, "completion_tokens": -1}):
            with (patch.object(pilot, "HTTPConnection") as make,
                  self.assertRaisesRegex(RuntimeError, "invalid test usage on repeat")):
                reply = make.return_value.getresponse.return_value
                reply.status = 200
                reply.read.return_value = json.dumps(dict(choices=[dict(finish_reason="stop")], usage=usage))
                pilot._ask("test", 51505, "key", "{}", pilot.briefing.BriefLensOutput, "repeat")
