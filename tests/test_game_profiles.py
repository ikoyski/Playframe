import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.analyzer import build_candidates
from playframe_worker.game_profiles import (
    PROFILE_NAMES,
    detect_game_profile,
    extract_profile_events,
    normalize_game_profile,
)


class GameProfileTests(unittest.TestCase):
    def test_normalizes_supported_profile_aliases(self):
        self.assertEqual(normalize_game_profile("Mobile Legends: Bang Bang"), "mlbb")
        self.assertEqual(normalize_game_profile("mlbb"), "mlbb")
        self.assertEqual(normalize_game_profile("wwz"), "world_war_z")
        self.assertEqual(normalize_game_profile("l4d2"), "left_4_dead_2")

    def test_extracts_mlbb_specific_announcements(self):
        events = extract_profile_events("mlbb", "SAVAGE MANIAC HAS SLAIN", 120.0)
        self.assertEqual({event["label"] for event in events}, {"SAVAGE", "MANIAC", "HAS SLAIN"})
        self.assertTrue(all(event["game_profile"] == "mlbb" for event in events))

    def test_extracts_codm_specific_events(self):
        events = extract_profile_events("codm", "HEADSHOT KINGSLAYER KILL CONFIRMED", 80.0)
        labels = {event["label"] for event in events}
        self.assertEqual(labels, {"HEADSHOT", "KINGSLAYER", "KILL CONFIRMED"})

    def test_extracts_left_4_dead_2_special_infected_cues(self):
        events = extract_profile_events("left_4_dead_2", "SMOKER BOOMER CHARGER", 45.0)
        labels = {event["label"] for event in events}
        self.assertEqual(labels, {"SMOKER", "BOOMER", "CHARGER"})

    def test_auto_detects_only_distinctive_signatures(self):
        profile, metadata = detect_game_profile([
            {"timestamp_seconds": 10.0, "text": "ROUND START HEADSHOT"},
            {"timestamp_seconds": 35.0, "text": "KINGSLAYER"},
        ])
        self.assertEqual(profile, "codm")
        self.assertEqual(metadata["method"], "distinctive_ocr_signature")

    def test_ambiguous_or_missing_signals_fall_back_to_generic(self):
        profile, metadata = detect_game_profile([
            {"timestamp_seconds": 10.0, "text": "VICTORY DOUBLE KILL"},
        ])
        self.assertEqual(profile, "generic")
        self.assertIn("fallback", metadata["method"])

    def test_generic_shooter_terms_do_not_auto_classify_as_codm(self):
        profile, _ = detect_game_profile([
            {"timestamp_seconds": 10.0, "text": "HEADSHOT LONG SHOT UNSTOPPABLE"},
        ])
        self.assertEqual(profile, "generic")

    def test_tank_alone_does_not_auto_classify_as_left_4_dead_2(self):
        profile, _ = detect_game_profile([
            {"timestamp_seconds": 10.0, "text": "TANK"},
        ])
        self.assertEqual(profile, "generic")

    def test_world_war_z_is_an_explicit_profile_without_claiming_visual_detection(self):
        self.assertEqual(PROFILE_NAMES["world_war_z"], "World War Z")
        self.assertEqual(extract_profile_events("world_war_z", "SWARM TANK", 22.0), [])

    def test_profile_name_is_used_for_candidate_titles(self):
        events = extract_profile_events("codm", "HEADSHOT", 40.0)
        candidates = build_candidates(
            120.0,
            events,
            [],
            [{"timestamp_seconds": 41.0, "confidence": 0.56}],
            game_profile="codm",
        )
        self.assertEqual(candidates[0]["title"], "CODM Headshot moment")
        self.assertIn("codm_ocr", candidates[0]["evidence_types"])


if __name__ == "__main__":
    unittest.main()
