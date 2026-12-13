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
            reply.read.return_value = b'{"choices":[{"finish_reason":"length"}]}'
            with self.assertRaisesRegex(RuntimeError, "^Incomplete test response$"):
                pilot.local_generation("test", None, "fictional", pilot.briefing.BriefLensOutput)
