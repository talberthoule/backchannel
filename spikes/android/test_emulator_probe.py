"""Offline tests of the emulator driver. No model inference or ADB access."""
import io
import json
from contextlib import redirect_stdout
import unittest
from unittest.mock import AsyncMock, call, patch

import emulator_probe as probe


class NanoDiagnostics(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Keep mocked results out of the real device logs.
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_synthetic_summary_separates_schema_detection_and_speaker(self):
        rows = [
            dict(fixture=1, private=False, schema_valid=True, expected_detection=True,
                 buyer_attributed=False, ignored="fictional marker"),
            dict(fixture=2, private=False, schema_valid=False),
            dict(fixture=3, private=False, schema_valid=True, expected_detection=True),
        ]
        status = "Nano finished - 2 of 3 schema valid"
        output = io.StringIO()
        with redirect_stdout(output):
            probe.summarize_synthetic("\n".join(map(json.dumps, rows)), status)
        self.assertIn("detection matches 2/3, buyer attribution 0/2", output.getvalue())
        self.assertNotIn("fictional marker", output.getvalue())
        with self.assertRaisesRegex(RuntimeError, "totals"):
            probe.summarize_synthetic("\n".join(map(json.dumps, rows)), "Nano finished - 3 of 3 schema valid")
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            probe.summarize_synthetic(json.dumps(rows[0]), status)
        rows[0]["private"] = True
        with self.assertRaisesRegex(RuntimeError, "non-synthetic"):
            probe.summarize_synthetic("\n".join(map(json.dumps, rows)), status)

    def test_reports_advertised_limit_separately_from_usable_input(self):
        good = dict(total_token_limit=4096, input_tokens=2000, generation_ms=750, schema_valid=True)
        skipped = dict(total_token_limit=4096, input_tokens=4096, no_output_space=True)
        output = probe.sample_counters([
            good, skipped, dict(good, generation_ms=500), dict(good, generation_ms=45000,
                                                              input_tokens=3000, schema_valid=False),
        ])
        self.assertIn("total token limit 4096", output)
        self.assertIn("skipped for length 1", output)
        self.assertIn("largest valid input in tokens 2000", output)
        self.assertIn("median valid generation in ms 625", output)
        self.assertIn("total token limit unknown", probe.sample_counters([{}]))
        for changed in (dict(good, total_token_limit=8192), dict(skipped, generation_ms=1),
                        dict(good, generation_ms="content"), dict(good, input_tokens=False),
                        dict(skipped, no_output_space=False), dict(good, total_token_limit=0)):
            with self.assertRaises(RuntimeError):
                probe.sample_counters([good, changed])

    def test_capabilities_are_independent_and_unknown_data_is_rejected(self):
        report = dict(speech_basic="available", speech_advanced="unavailable",
                      conversation_summary="downloadable", structured_output="available")
        result = probe.feature_statuses(json.dumps(report))
        for name, state in report.items():
            self.assertIn(f"{name}={state}", result)
        for changed in ({"other": "unknown"}, {"speech_basic": "unexpected value"},
                        {"structured_output": "downloading"}):
            with self.assertRaises(RuntimeError):
                probe.feature_statuses(json.dumps({**report, **changed}))

    async def test_relaunch_on_unavailable_requires_no_audio_grant(self):
        device = AsyncMock()
        responses = {
            "getprop ro.kernel.qemu": "1",
            f"run-as {probe.APP} cat files/features.json": json.dumps(dict(
                speech_basic="available", speech_advanced="unavailable", conversation_summary="unavailable",
                structured_output="error")),
        }
        listings = iter(["1.txt", ""])
        device.execute_shell.side_effect = lambda cmd: (
            next(listings) if cmd.endswith("ls -A files") else responses.get(cmd, "")
        )
        with (
            patch.object(probe, "AndroidAdbDriver", return_value=device),
            patch.object(probe, "AdbClient"),
            patch.object(probe.subprocess, "run") as run,
            patch.object(probe.asyncio, "sleep") as sleep,
            patch.object(probe, "tap") as tap,
            patch.object(probe, "find", side_effect=[{"text": "Nano unavailable"},
                                                   {"text": "Nano requires download"}, {}, {}]),
        ):
            await probe.probe("emulator-5580", "probe.apk", None)
        sleep.assert_awaited_once_with(45)
        self.assertEqual(device.launch_app.await_count, 2)
        self.assertEqual(tap.await_args_list, [call(device, "Test Nano"), call(device, "Test Nano"),
                                              call(device, "Erase local probe data"),
                                              call(device, "Erase local probe data")])
        self.assertEqual(run.call_args_list, [
            call(["adb", "-s", "emulator-5580", "install", "probe.apk"], check=True),
            call(["adb", "-s", "emulator-5580", "uninstall", probe.APP], check=True),
        ])
        device.disconnect.assert_awaited_once()

    async def test_erase_rejects_unexpected_leftovers_without_disclosing_names(self):
        for listings in [["other"], ["1.txt", "other"]]:
            device = AsyncMock()
            remaining = iter(listings)
            device.execute_shell.side_effect = lambda cmd: next(remaining) if cmd.endswith("ls -A files") else ""
            with (
                patch.object(probe, "tap"),
                patch.object(probe, "find"),
                self.assertRaises(RuntimeError) as failure,
            ):
                await probe.erase(device)
            self.assertNotIn("other", str(failure.exception))

    async def test_inconclusive_status_fails(self):
        with (
            patch.object(probe, "tap"),
            patch.object(probe, "find", return_value={"text": "Nano status unknown"}),
            self.assertRaisesRegex(RuntimeError, "Inconclusive"),
        ):
            await probe.check_nano(AsyncMock(), True)

    async def test_never_installs_on_a_non_emulator(self):
        device = AsyncMock()
        device.execute_shell.return_value = "0"
        with (
            patch.object(probe, "AndroidAdbDriver", return_value=device),
            patch.object(probe, "AdbClient"),
            patch.object(probe.subprocess, "run") as run,
            self.assertRaisesRegex(RuntimeError, "physical"),
        ):
            await probe.probe("emulator-5580", "probe.apk", None)
        run.assert_not_called()
        device.disconnect.assert_awaited_once()
