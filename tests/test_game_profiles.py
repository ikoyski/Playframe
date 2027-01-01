import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
sys.path.insert(0, str(ROOT / "server"))

from playframe_worker.game_profiles.detector import (
    detect_game_profile,
    detect_game_profile_from_frames,
    extract_profile_events,
    resolve_game_profile,
)
from playframe_worker.analyzer import build_candidates
from playframe_worker.game_profiles.registry import GAME_PROFILES, get_game_profile
from app.creative_director import build_evidence_payload


class GameProfileTests(unittest.TestCase):
    def test_registry_contains_all_initial_profiles(self):
        self.assertEqual(
            set(GAME_PROFILES),
            {"mlbb", "codm", "world_war_z", "left_4_dead_2", "generic"},
        )

    def test_auto_detection_requires_visible_game_identity_and_finds_codm(self):
        samples = [
            {"timestamp_seconds": 0, "text": "CALL OF DUTY MOBILE"},
            {"timestamp_seconds": 12, "text": "HEADSHOT TRIPLE KILL"},
        ]
        profile, detection = resolve_game_profile("auto", samples)
        self.assertEqual(profile.profile_id, "codm")
        self.assertEqual(detection["method"], "auto")
        self.assertGreaterEqual(detection["confidence"], 0.97)

    def test_auto_detection_recognizes_mlbb_and_world_war_z_abbreviations(self):
        mlbb = detect_game_profile([{"timestamp_seconds": 0, "text": "MLBB MATCH"}])
        wwz = detect_game_profile([{"timestamp_seconds": 0, "text": "WWZ"}])
        self.assertEqual(mlbb["resolved_profile"], "mlbb")
        self.assertEqual(wwz["resolved_profile"], "world_war_z")

    def test_auto_detection_falls_back_to_generic_when_identity_is_not_visible(self):
        samples = [
            {"timestamp_seconds": 0, "text": "HEADSHOT DOUBLE KILL"},
            {"timestamp_seconds": 6, "text": "VICTORY"},
        ]
        profile, detection = resolve_game_profile("auto", samples)
        self.assertEqual(profile.profile_id, "generic")
        self.assertEqual(detection["confidence"], 0.0)

    def test_manual_profile_selection_works_without_branding(self):
        profile, detection = resolve_game_profile(
            "codm",
            [{"timestamp_seconds": 0, "text": "HEADSHOT TRIPLE KILL"}],
        )
        self.assertEqual(profile.profile_id, "codm")
        self.assertEqual(detection["method"], "manual")
        self.assertEqual(detection["confidence"], 1.0)

    def test_profile_aliases_resolve_canonical_game_ids(self):
        self.assertEqual(get_game_profile("Call of Duty: Mobile").profile_id, "codm")
        self.assertEqual(get_game_profile("L4D2").profile_id, "left_4_dead_2")

    def test_codm_event_vocabulary_is_distinct(self):
        profile = get_game_profile("codm")
        events = extract_profile_events(
            [{"timestamp_seconds": 12.0, "text": "HEADSHOT! FURY KILL! TRIPLE KILL!"}],
            profile,
        )
        labels = {event["label"] for event in events}
        self.assertIn("HEADSHOT", labels)
        self.assertIn("FURY KILL", labels)
        self.assertIn("TRIPLE KILL", labels)
        self.assertTrue(all(event["game_profile"] == "codm" for event in events))

    def test_codm_medal_and_assist_text_creates_highlight_events(self):
        events = extract_profile_events(
            [{"timestamp_seconds": 20.0, "text": "ONE SHOT ONE KILL! SAVIOR! MINOR ASSIST! NORMAL KILL!"}],
            get_game_profile("codm"),
        )
        labels = {event["label"] for event in events}
        self.assertTrue({
            "ONE SHOT ONE KILL", "SAVIOR", "MINOR ASSIST", "NORMAL KILL"
        }.issubset(labels))

    def test_world_war_z_and_left_4_dead_have_separate_event_vocabularies(self):
        wwz = extract_profile_events(
            [{"timestamp_seconds": 5, "text": "SWARM INCOMING! EXTRACTION"}],
            get_game_profile("world_war_z"),
        )
        l4d = extract_profile_events(
            [{"timestamp_seconds": 5, "text": "TANK! INCAPACITATED! SAFE ROOM"}],
            get_game_profile("left_4_dead_2"),
        )
        self.assertIn("SWARM INCOMING", {event["label"] for event in wwz})
        self.assertIn("EXTRACTION", {event["label"] for event in wwz})
        self.assertIn("TANK", {event["label"] for event in l4d})
        self.assertIn("INCAPACITATED", {event["label"] for event in l4d})

    def test_profile_specific_candidates_use_the_matching_game_label(self):
        codm_events = extract_profile_events(
            [{"timestamp_seconds": 20, "text": "HEADSHOT FURY KILL"}],
            get_game_profile("codm"),
        )
        candidates = build_candidates(120, codm_events, [], [], game_profile="codm")
        self.assertEqual(candidates[0]["title"], "CODM Fury Kill moment")
        self.assertIn("codm_ocr", candidates[0]["evidence_types"])

    def test_unknown_profile_falls_back_to_generic(self):
        profile, detection = resolve_game_profile("made_up_game", [])
        self.assertEqual(profile.profile_id, "generic")
        self.assertEqual(detection["method"], "fallback")


    def test_cloud_visual_detection_uses_server_vision_callback(self):
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(3):
                frame = Path(temporary) / f"frame-{index}.jpg"
                frame.write_bytes(b"frame")
                frames.append(frame)

            calls = []

            def vision_request(operation, prompt, images):
                calls.append((operation, prompt, images))
                return {
                    "result": {
                        "game_profile": "codm",
                        "confidence": 0.97,
                        "visual_evidence": [
                            "First-person weapon view with centered crosshair",
                            "Mobile FPS HUD and minimap layout",
                        ],
                    },
                    "model": "qwen/qwen3.7-flash",
                    "usage": {"prompt_tokens": 300, "completion_tokens": 40},
                }

            profile, detection = resolve_game_profile(
                "auto",
                [{"timestamp_seconds": 0, "text": "generic gameplay"}],
                frames=frames,
                vision_request=vision_request,
            )

        self.assertEqual(profile.profile_id, "codm")
        self.assertEqual(detection["method"], "visual")
        self.assertEqual(detection["vision_provider"], "openrouter")
        self.assertEqual(detection["vision_model"], "qwen/qwen3.7-flash")
        self.assertEqual(calls[0][0], "game_detection")
        self.assertEqual(len(calls[0][2]), 3)

    def test_auto_detection_accepts_multiple_game_specific_hud_signatures(self):
        cases = {
            "mlbb": [{"text": "LORD RETRIBUTION BATTLE SPELL"}],
            "codm": [{"text": "OPERATOR SKILL SCORESTREAK LOADOUT"}],
            "world_war_z": [{"text": "SPECIAL INFECTED SWARM INCOMING AUTOTURRET"}],
            "left_4_dead_2": [{"text": "SAFE ROOM INCAPACITATED WITCH CROWNED"}],
        }
        for expected, samples in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(detect_game_profile(samples)["resolved_profile"], expected)

    def test_codm_auto_detection_recognizes_observed_lobby_faction_and_medal_ocr(self):
        cases = [
            [
                {"text": "TEAM DEATHMATCH CROSSFIRE SPAWN LOCATION"},
                {"text": "SPECIAL FORCES 40 VS 34 GUERRILLA SQUAD"},
            ],
            [
                {"text": "FRONTLINE CRASH SPAWN LOCATION"},
                {"text": "ONE SHOT ONE KILL SAVIOR NORMAL KILL MINOR ASSIST"},
            ],
        ]
        for samples in cases:
            with self.subTest(samples=samples):
                detection = detect_game_profile(samples)
                self.assertEqual(detection["resolved_profile"], "codm")
                self.assertEqual(detection["method"], "auto")
                self.assertTrue(detection["matched_signatures"])

    def test_codm_auto_detection_does_not_rely_on_generic_fps_or_single_medal_words(self):
        detection = detect_game_profile([
            {"text": "FRONTLINE SAVIOR NORMAL KILL"},
        ])
        self.assertEqual(detection["resolved_profile"], "generic")

    def test_visual_detection_falls_back_to_generic_for_unsupported_or_uncertain_game(self):
        with tempfile.TemporaryDirectory() as temporary:
            frame = Path(temporary) / "frame.jpg"
            frame.write_bytes(b"frame")
            with patch.dict(os.environ, {
                "PLAYFRAME_POV_VISION_URL": "http://127.0.0.1:11434/api/generate",
                "PLAYFRAME_POV_VISION_MODEL": "test-vision-model",
            }):
                with patch("playframe_worker.game_profiles.detector.requests.post") as post:
                    class Response:
                        def raise_for_status(self): return None
                        def json(self):
                            return {"response": json.dumps({
                                "game_profile": "generic",
                                "confidence": 0.99,
                                "visual_evidence": ["unsupported game HUD"],
                            })}
                    post.return_value = Response()
                    result = detect_game_profile_from_frames([frame])
        self.assertEqual(result["resolved_profile"], "generic")

    def test_visual_detection_fallback_identifies_supported_game_with_two_cues(self):
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(3):
                frame = Path(temporary) / f"frame-{index}.jpg"
                frame.write_bytes(f"frame-{index}".encode("ascii"))
                frames.append(frame)
            with patch.dict(os.environ, {
                "PLAYFRAME_POV_VISION_URL": "http://127.0.0.1:11434/api/generate",
                "PLAYFRAME_POV_VISION_MODEL": "test-vision-model",
            }):
                with patch("playframe_worker.game_profiles.detector.requests.post") as post:
                    class Response:
                        def raise_for_status(self): return None
                        def json(self):
                            return {"response": json.dumps({
                                "game_profile": "codm",
                                "confidence": 0.97,
                                "visual_evidence": [
                                    "first-person weapon view and centered crosshair",
                                    "CODM-style mobile shooter HUD and minimap",
                                ],
                            })}
                    post.return_value = Response()
                    profile, detection = resolve_game_profile(
                        "auto", [{"text": "generic gameplay"}], frames=frames
                    )
                    self.assertEqual(post.call_args.kwargs["json"]["options"]["num_ctx"], 8192)
                    request_payload = post.call_args.kwargs["json"]
                    self.assertEqual(request_payload["options"]["num_predict"], 384)
                    self.assertIn("Guerrilla Squad", request_payload["prompt"])
                    self.assertIn("One Shot One Kill", request_payload["prompt"])
        self.assertEqual(profile.profile_id, "codm")
        self.assertEqual(detection["method"], "visual")
        self.assertGreaterEqual(detection["confidence"], 0.90)
        self.assertEqual(len(detection["visual_evidence"]), 2)

    def test_creative_evidence_contains_profile_specific_guidance(self):
        report = {
            "game_profile_resolved": "codm",
            "game_profile_context": {
                "display_name": "Call of Duty: Mobile",
                "highlight_priorities": ["kill-feed sequences", "headshots"],
                "caption_guidance": "Use FPS terminology.",
                "hashtag_guidance": ["CODM"],
            },
            "candidates": [{
                "candidate_id": "H001",
                "title": "CODM Headshot moment",
                "start_seconds": 10,
                "end_seconds": 25,
                "peak_seconds": 17,
                "confidence": 0.9,
                "evidence_types": ["codm_ocr"],
                "ocr_events": [{"label": "HEADSHOT", "timestamp_seconds": 17, "weight": 0.84}],
                "audio_peaks": [],
                "scene_changes": [],
            }],
        }
        evidence = build_evidence_payload(report)
        self.assertEqual(evidence["game_profile"], "codm")
        self.assertEqual(evidence["game_profile_context"]["display_name"], "Call of Duty: Mobile")
        self.assertIn("headshots", evidence["game_profile_context"]["highlight_priorities"])


if __name__ == "__main__":
    unittest.main()
