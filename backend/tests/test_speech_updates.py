import unittest
from unittest import mock
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.config import MODEL_REDIRECTS, MODEL_REGISTRY
from app.services import llm, openai_transcriber as speech
from app.services.batch_transcriber import filter_transcript_text
from app.services.local_transcriber import create_transcriber
from app.services.openai_realtime import _session_update_payload
from app.services.pii import shield, vault
from app.services.pii.recognizers import (
    ORG, PERSON, PHONE, LOCATION, RosterEntry, find_roster, resolve_spans,
)
from app.services.speaker_diarizer import SpeakerDiarizer


def setUpModule():
    # Fake provider clients have no settings database.
    unittest.enterModuleContext(mock.patch("app.services.transcription_runtime.audio_lock_reason", return_value=""))


class SpeechUpdates(unittest.IsolatedAsyncioTestCase):
    def test_saved_ids_resolve_without_being_offered(self):
        choices = {m["id"] for m in MODEL_REGISTRY}
        self.assertTrue(choices.isdisjoint(MODEL_REDIRECTS))
        for old, current in MODEL_REDIRECTS.items():
            self.assertEqual(current, llm.registry_entry(old)["id"])
        self.assertIsNone(llm.registry_entry("endpoint:local:gemini-3.5-flash"))

    async def test_transcribe_uses_speech_endpoint_and_bills_duration(self):
        client = SimpleNamespace(post=AsyncMock(return_value=Mock(json=lambda: {"text": "Test words"})))
        engine = create_transcriber("gpt-transcribe", language="fr")
        self.assertIsInstance(engine, speech.OpenAITranscriber)
        engine._client = client
        with (
            patch.object(speech, "resolve_provider_key", AsyncMock(return_value="test")),
            patch.object(speech, "record_token_usage", AsyncMock()) as usage,
        ):
            self.assertEqual("Test words", await engine.transcribe_segment(b"\x00\x10" * 16000))
        form = client.post.await_args.kwargs["data"]
        self.assertEqual(form["languages[]"], "fr")
        self.assertNotIn("language", form)
        self.assertEqual(usage.await_args.args[-1]["seconds"], 1)
        live = _session_update_payload("gpt-transcribe", "fr")
        self.assertEqual(live["session"]["audio"]["input"]["transcription"]["languages"], ["fr"])

    def test_local_pause_keeps_hard_limits(self):
        with patch("app.services.speaker_diarizer.VoiceActivityDetector"):
            vad = SpeakerDiarizer()
        bounds = vad._min_segment_samples, vad._max_segment_samples
        vad.allow_local_pauses()
        self.assertGreaterEqual(vad._silence_gap_samples, 15200)
        self.assertEqual(bounds, (vad._min_segment_samples, vad._max_segment_samples))

    def test_single_word_requires_clear_energy_and_a_stronger_local_model(self):
        model = "local-parakeet-tdt-0.6b-v3"
        for word in ("Insights.", "Yes", "Nein!", "Those."):
            self.assertEqual(word, filter_transcript_text(word, local_model=model, clear_speech=True))
            self.assertIsNone(filter_transcript_text(word, local_model=model))
            self.assertIsNone(filter_transcript_text(word, local_model="local-whisper-base", clear_speech=True))
            self.assertIsNone(filter_transcript_text(word))
        for noise in ("In the process, we make a process that is made of a process that is made of a pr",
                      "[S] [S]", "(Sings) (Sings)", "2, 1, 2, 3, 4, 5, 6, 6.", "Thanks for watching!", "um"):
            self.assertIsNone(filter_transcript_text(noise, local_model=model, clear_speech=True))


class RosterVariants(unittest.IsolatedAsyncioTestCase):
    def matches(self, text, *entries):
        return resolve_spans(find_roster(text, list(entries), {ORG, PERSON, PHONE, LOCATION}))

    def test_thresholds_adjacency_and_capitalized_surname(self):
        person = RosterEntry("Caleb Whitman", PERSON)
        self.assertEqual(self.matches("Calbe whitmen", person)[0].value, person.value)
        self.assertEqual(self.matches("Whitmen", person)[0].value, person.value)
        self.assertFalse(self.matches("whitmen", person))
        self.assertFalse(self.matches("calbe and whitmen", person))
        self.assertFalse(self.matches("Jash", RosterEntry("Josh", PERSON)))
        self.assertFalse(self.matches("1234567", RosterEntry("1234568", PHONE)))
        self.assertFalse(self.matches("meeting", RosterEntry("Meating", ORG)))
        self.assertFalse(self.matches("Caleb", RosterEntry("Caleg", PERSON), RosterEntry("Calef", PERSON)))
        self.assertEqual(self.matches("McDonald", RosterEntry("Mc Donald", PERSON))[0].value, "Mc Donald")
        self.assertEqual(self.matches("Cyburdine", RosterEntry("Cyberdyne", ORG))[0].value, "Cyberdyne")

    async def test_preview_shares_tokens_across_exact_alias_and_split_spellings(self):
        settings = shield.ShieldSettings(enabled=True, ner=False, protected_terms=[
            {"value": "Cyberdyne", "category": ORG, "aliases": ["Skysystems"]},
        ])
        with patch.object(shield, "get_settings", AsyncMock(return_value=settings)):
            result = await shield.preview(None, "Cyberdyne, Cyber dine, Cyberdine and Skysystems")
        self.assertEqual(len(result["findings"]), 4)
        self.assertEqual(len({f["token"] for f in result["findings"]}), 1)
        self.assertLess(result["findings"][1]["score"], 1.0)

    async def test_variants_encrypted_in_one_row(self):
        from cryptography.fernet import Fernet
        row = SimpleNamespace(variants_encrypted=None, category=ORG)
        db = SimpleNamespace(scalar=AsyncMock(return_value=row))
        with patch.object(vault, "_get_fernet", return_value=Fernet(Fernet.generate_key())):
            for _ in range(2):
                await vault.note_variant(db, None, "[ORG_1]", "Cyber dine")
            self.assertNotIn("Cyber", row.variants_encrypted)
            self.assertEqual(vault.variants(row), ["Cyber dine"])
