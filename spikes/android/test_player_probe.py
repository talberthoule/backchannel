"""Offline controls for the two synthetic Android audio sources."""
import math
import unittest

from player_probe import check_audio


def tone(hz):
    return [round(4000 * math.sin(2 * math.pi * hz * i / 48000)) for i in range(48000)]


class PlaybackTests(unittest.TestCase):
    def test_distinct_tones_in_center_of_recording(self):
        for hz in (440, 660):
            with self.subTest(hz=hz):
                samples = [0] * 48000 + tone(hz) + [0] * 48000
                self.assertEqual(check_audio(samples, hz), 4000)

    def test_wrong_or_absent_source_fails(self):
        for samples in (tone(660), [0] * 48000):
            with self.assertRaisesRegex(RuntimeError, "Wrong source"):
                check_audio(samples, 440)

    def test_leak_from_other_uid_fails(self):
        mixed = [a + b // 10 for a, b in zip(tone(440), tone(660))]
        with self.assertRaisesRegex(RuntimeError, "mixed audio"):
            check_audio(mixed, 440)

    def test_blocked_checks_entire_recording(self):
        samples = [0] * 96000
        self.assertEqual(check_audio(samples, None), 0)
        samples[-1] = -42
        with self.assertRaisesRegex(RuntimeError, "Blocked audio"):
            check_audio(samples, None)
