import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.analyzer import build_candidates, extract_mlbb_events, normalize_ocr_text


class GameplayAnalysisTests(unittest.TestCase):
    def test_normalize_ocr_text(self):
        self.assertEqual(normalize_ocr_text("Savage!!!  Triple-Kill"), "SAVAGE TRIPLE KILL")

    def test_detects_high_value_mlbb_announcements(self):
        events = extract_mlbb_events(
            "Enemy team wiped out! LEGENDARY! SAVAGE",
            123.4,
        )
        labels = {event["label"] for event in events}
        self.assertIn("WIPED OUT", labels)
        self.assertIn("LEGENDARY", labels)
        self.assertIn("SAVAGE", labels)
        self.assertTrue(all(0 < event["weight"] <= 1 for event in events))

    def test_deduplicates_persistent_ocr_overlay(self):
        seen = {}
        first = extract_mlbb_events("SAVAGE", 100.0, seen)
        second = extract_mlbb_events("SAVAGE", 105.0, seen)
        third = extract_mlbb_events("SAVAGE", 112.0, seen)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 0)
        self.assertEqual(len(third), 1)

    def test_candidate_combines_ocr_audio_and_scene_evidence(self):
        events = extract_mlbb_events("SAVAGE", 120.0)
        audio = [{
            "timestamp_seconds": 122.0,
            "rms": 2300.0,
            "sample_peak": 7000,
            "confidence": 0.61,
        }]
        candidates = build_candidates(500.0, events, [119.0, 121.5], audio)
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["title"], "MLBB Savage moment")
        self.assertEqual(candidate["start_seconds"], 108.0)
        self.assertEqual(candidate["end_seconds"], 138.0)
        self.assertEqual(
            candidate["evidence_types"],
            ["mlbb_ocr", "audio_peak", "scene_change"],
        )
        self.assertGreaterEqual(candidate["confidence"], 0.99)

    def test_audio_only_candidate_is_lower_confidence(self):
        candidates = build_candidates(
            90.0,
            [],
            [31.0],
            [{"timestamp_seconds": 32.0, "confidence": 0.55}],
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["title"], "High-activity gameplay moment")
        self.assertLess(candidates[0]["confidence"], 0.7)

    def test_scene_changes_alone_do_not_create_highlights(self):
        self.assertEqual(build_candidates(120.0, [], [10, 30, 50], []), [])

    def test_candidate_windows_are_clamped_to_media_duration(self):
        candidates = build_candidates(
            20.0,
            extract_mlbb_events("MANIAC", 18.0),
            [],
            [],
        )
        self.assertEqual(candidates[0]["start_seconds"], 6.0)
        self.assertEqual(candidates[0]["end_seconds"], 20.0)


if __name__ == "__main__":
    unittest.main()
