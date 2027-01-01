import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.pov_evaluator import (
    evaluate_candidate_pov,
    normalize_pov_assessment,
    _vision_prompt,
)


class FakeVisionResponse:
    def __init__(self, assessment):
        self.assessment = assessment

    def raise_for_status(self):
        return None

    def json(self):
        return {"response": json.dumps(self.assessment)}


class PovEvaluatorTests(unittest.TestCase):
    def test_unrelated_global_event_is_rejected_when_confident(self):
        result = normalize_pov_assessment({
            "classification": "unrelated_global_event",
            "pov_score": 82,
            "confidence": 0.94,
            "rationale": "A global kill banner appears while the visible hero walks elsewhere.",
            "visible_evidence": ["The hero is traversing an empty lane"],
        })

        self.assertEqual(result["verdict"], "reject")
        self.assertEqual(result["score"], 20)
        self.assertEqual(result["classification"], "unrelated_global_event")

    def test_direct_combat_is_qualified_when_confident(self):
        result = normalize_pov_assessment({
            "classification": "direct_combat",
            "pov_score": 91,
            "confidence": 0.91,
            "rationale": "The POV hero visibly attacks an enemy hero.",
            "visible_evidence": ["The player's hero uses an ability against an enemy"],
        })

        self.assertEqual(result["verdict"], "qualified")
        self.assertEqual(result["score"], 91)

    def test_pov_score_uses_deterministic_weighted_components(self):
        result = normalize_pov_assessment({
            "classification": "direct_combat",
            "confidence": 0.9,
            "score_breakdown": {
                "player_action": 100,
                "enemy_interaction": 80,
                "visible_outcome": 60,
                "gameplay_context": 40,
                "continuity": 20,
            },
            "rationale": "The controlled hero is visibly engaged in combat.",
        })

        self.assertEqual(result["score"], 74)
        self.assertEqual(result["verdict"], "qualified")
        self.assertEqual(result["score_breakdown"]["player_action"], 100)
        self.assertEqual(result["score_breakdown"]["continuity"], 20)

    def test_low_confidence_classification_requires_review(self):
        result = normalize_pov_assessment({
            "classification": "direct_combat",
            "pov_score": 90,
            "confidence": 0.48,
            "rationale": "The images are ambiguous.",
        })

        self.assertEqual(result["verdict"], "needs_review")

    def test_missing_local_vision_configuration_leaves_candidates_unverified(self):
        candidate = {
            "candidate_id": "H001",
            "confidence": 0.98,
            "start_seconds": 10.0,
            "end_seconds": 40.0,
            "peak_seconds": 22.0,
        }
        with patch.dict(os.environ, {
            "PLAYFRAME_POV_VISION_URL": "",
            "PLAYFRAME_POV_VISION_MODEL": "",
        }):
            summary = evaluate_candidate_pov([candidate], [], 3.0)

        self.assertEqual(summary["status"], "not_configured")
        self.assertEqual(candidate["pov_assessment"]["verdict"], "unverified")
        self.assertEqual(candidate["pov_assessment"]["status"], "not_configured")

    def test_local_vision_rejects_global_event_when_pov_is_inactive(self):
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(5):
                frame = Path(temporary) / f"frame-{index + 1:05d}.jpg"
                frame.write_bytes(f"sample-frame-{index}".encode("ascii"))
                frames.append(frame)

            candidate = {
                "candidate_id": "H001",
                "title": "MLBB Savage moment",
                "confidence": 0.99,
                "start_seconds": 0.0,
                "end_seconds": 12.0,
                "peak_seconds": 6.0,
            }
            assessment = {
                "classification": "unrelated_global_event",
                "pov_score": 10,
                "confidence": 0.96,
                "rationale": "The global announcement appears while the hero walks through an empty lane.",
                "visible_evidence": ["No enemy or combat is visible in the main playfield"],
            }
            progress = []
            with patch.dict(os.environ, {
                "PLAYFRAME_POV_VISION_URL": "http://127.0.0.1:11434/api/generate",
                "PLAYFRAME_POV_VISION_MODEL": "test-vision-model",
                "PLAYFRAME_POV_MAX_CANDIDATES": "12",
            }):
                with patch(
                    "playframe_worker.pov_evaluator.requests.post",
                    return_value=FakeVisionResponse(assessment),
                ) as post:
                    summary = evaluate_candidate_pov(
                        [candidate], frames, 3.0,
                        progress=lambda percent, message: progress.append((percent, message)),
                    )

            self.assertEqual(summary["status"], "complete")
            self.assertEqual(summary["evaluated_count"], 1)
            self.assertEqual(summary["rejected_count"], 1)
            self.assertEqual(candidate["pov_assessment"]["verdict"], "reject")
            self.assertEqual(post.call_count, 1)
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["model"], "test-vision-model")
            self.assertEqual(payload["options"]["num_predict"], 1024)
            self.assertEqual(payload["options"]["num_ctx"], 8192)
            self.assertEqual(post.call_args.kwargs["timeout"], 120)
            self.assertTrue(payload["images"])
            self.assertIn("Do not use the minimap", payload["prompt"])
            self.assertIn("any game genre", payload["prompt"].lower())
            self.assertIn("hostile npcs", payload["prompt"].lower())
            self.assertNotIn("mlbb", payload["prompt"].lower())
            self.assertTrue(progress)


    def test_openrouter_uses_one_batched_request_for_four_candidates(self):
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(80):
                frame = Path(temporary) / f"frame-{index:05d}.jpg"
                frame.write_bytes(f"jpeg-frame-{index}".encode("ascii"))
                frames.append(frame)

            candidates = [
                {
                    "candidate_id": f"H{index + 1:03d}",
                    "title": "Gameplay moment",
                    "confidence": 0.95 - (index * 0.01),
                    "start_seconds": float(index * 15),
                    "end_seconds": float(index * 15 + 12),
                    "peak_seconds": float(index * 15 + 6),
                }
                for index in range(5)
            ]
            captured = {}

            def vision_request(operation, prompt, images):
                captured["operation"] = operation
                captured["prompt"] = prompt
                captured["images"] = images
                return {
                    "result": {
                        "assessments": [
                            {
                                "candidate_id": candidate["candidate_id"],
                                "assessment": {
                                    "classification": "unrelated_global_event",
                                    "pov_score": 10,
                                    "confidence": 0.96,
                                    "rationale": "A global event appears while the main POV is inactive.",
                                    "visible_evidence": ["The player is walking away from the event"],
                                },
                            }
                            for candidate in candidates[:4]
                        ]
                    },
                    "model": "qwen/qwen3.7-flash",
                    "usage": {"prompt_tokens": 1200, "completion_tokens": 300},
                }

            summary = evaluate_candidate_pov(
                candidates,
                frames,
                1.0,
                game_profile="generic",
                vision_request=vision_request,
            )

        self.assertEqual(captured["operation"], "pov_batch")
        self.assertEqual(len(captured["images"]), 12)
        self.assertIn("H001", captured["prompt"])
        self.assertIn("H004", captured["prompt"])
        self.assertEqual(summary["provider"], "openrouter")
        self.assertEqual(summary["model"], "qwen/qwen3.7-flash")
        self.assertEqual(summary["request_count"], 1)
        self.assertEqual(summary["evaluated_count"], 4)
        self.assertEqual(summary["rejected_count"], 4)
        self.assertEqual(summary["unverified_count"], 1)
        self.assertEqual(candidates[0]["pov_assessment"]["verdict"], "reject")
        self.assertEqual(candidates[4]["pov_assessment"]["status"], "not_evaluated")

    def test_openrouter_batch_failure_is_reported_as_unavailable_with_detail(self):
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(40):
                frame = Path(temporary) / f"frame-{index:05d}.jpg"
                frame.write_bytes(b"jpeg-frame")
                frames.append(frame)

            candidates = [{
                "candidate_id": "H001",
                "title": "Gameplay moment",
                "confidence": 0.95,
                "start_seconds": 10.0,
                "end_seconds": 22.0,
                "peak_seconds": 16.0,
            }]

            def vision_request(_operation, _prompt, _images):
                raise RuntimeError("upstream gateway returned 502")

            summary = evaluate_candidate_pov(
                candidates,
                frames,
                1.0,
                game_profile="generic",
                vision_request=vision_request,
            )

        self.assertEqual(summary["status"], "unavailable")
        self.assertEqual(summary["evaluated_count"], 0)
        self.assertIn("upstream gateway returned 502", summary["error"])
        self.assertEqual(candidates[0]["pov_assessment"]["verdict"], "unverified")

    def test_mlbb_support_assist_requires_visible_same_fight_contribution(self):
        common = {
            "classification": "relevant_setup",
            "confidence": 0.96,
            "score_breakdown": {
                "player_action": 88,
                "enemy_interaction": 82,
                "visible_outcome": 76,
                "gameplay_context": 90,
                "continuity": 85,
            },
            "kill_attribution": "player_assist",
            "kill_confidence": 0.96,
            "hero_name": "Angela",
            "hero_role": "support",
            "hero_role_confidence": 0.97,
        }
        visible = normalize_pov_assessment({
            **common,
            "support_assist_on_screen": True,
            "support_assist_evidence": [
                "Angela is visible beside the allied hero during the fight",
                "A shield is applied before the ally eliminates the enemy",
            ],
        }, game_profile="mlbb")
        off_screen = normalize_pov_assessment({
            **common,
            "support_assist_on_screen": False,
            "support_assist_evidence": ["Only a global kill banner is visible"],
        }, game_profile="mlbb")
        unclear = normalize_pov_assessment(common, game_profile="mlbb")

        self.assertEqual(visible["verdict"], "qualified")
        self.assertEqual(visible["hero_role"], "support")
        self.assertEqual(visible["kill_verdict"], "confirmed_player_assist")
        self.assertEqual(visible["support_assist_on_screen"], True)
        self.assertEqual(off_screen["kill_verdict"], "excluded")
        self.assertEqual(unclear["kill_verdict"], "needs_review")

    def test_mlbb_prompt_explains_support_role_and_on_screen_assist_rule(self):
        prompt = _vision_prompt({
            "start_seconds": 0,
            "end_seconds": 20,
        }, game_profile="mlbb").lower()
        self.assertIn("mobile legends", prompt)
        self.assertIn("hero_role", prompt)
        self.assertIn("support_assist_on_screen", prompt)
        self.assertIn("healing", prompt)
        self.assertIn("off-screen", prompt)

    def test_candidates_over_evaluation_limit_remain_unverified(self):
        candidates = [
            {
                "candidate_id": f"H{index:03d}",
                "confidence": 1.0 - (index / 100),
                "start_seconds": float(index * 30),
                "end_seconds": float(index * 30 + 20),
                "peak_seconds": float(index * 30 + 10),
            }
            for index in range(1, 4)
        ]
        with patch.dict(os.environ, {
            "PLAYFRAME_POV_VISION_URL": "http://127.0.0.1:11434/api/generate",
            "PLAYFRAME_POV_VISION_MODEL": "test-vision-model",
            "PLAYFRAME_POV_MAX_CANDIDATES": "1",
        }):
            with patch(
                "playframe_worker.pov_evaluator.requests.post",
                return_value=FakeVisionResponse({
                    "classification": "direct_combat",
                    "pov_score": 90,
                    "confidence": 0.9,
                    "rationale": "The player fights an enemy.",
                }),
            ):
                with tempfile.TemporaryDirectory() as temporary:
                    frames = []
                    for index in range(40):
                        frame = Path(temporary) / f"frame-{index + 1:05d}.jpg"
                        frame.write_bytes(b"frame")
                        frames.append(frame)
                    summary = evaluate_candidate_pov(candidates, frames, 3.0)

        self.assertEqual(summary["evaluated_count"], 1)
        self.assertEqual(summary["unverified_count"], 2)
        self.assertEqual(candidates[0]["pov_assessment"]["verdict"], "qualified")
        self.assertEqual(candidates[1]["pov_assessment"]["verdict"], "unverified")
        self.assertEqual(candidates[2]["pov_assessment"]["verdict"], "unverified")



    def test_player_kill_requires_high_confidence_direct_pov_and_visible_outcome(self):
        result = normalize_pov_assessment({
            "classification": "direct_combat",
            "confidence": 0.94,
            "score_breakdown": {
                "player_action": 92,
                "enemy_interaction": 88,
                "visible_outcome": 91,
                "gameplay_context": 80,
                "continuity": 82,
            },
            "kill_attribution": "player_kill",
            "kill_confidence": 0.96,
            "kill_rationale": "The controlled player visibly attacks a hostile NPC and the same enemy is eliminated.",
            "kill_evidence": ["The player-controlled character lands the final visible attack", "The hostile enemy disappears after the exchange"],
        })

        self.assertEqual(result["verdict"], "qualified")
        self.assertEqual(result["kill_attribution"], "player_kill")
        self.assertEqual(result["kill_verdict"], "confirmed_player_kill")
        self.assertGreaterEqual(result["kill_confidence"], 0.85)

    def test_teammate_and_global_kills_never_become_player_kills(self):
        common = {
            "classification": "direct_combat",
            "confidence": 0.94,
            "score_breakdown": {
                "player_action": 92,
                "enemy_interaction": 88,
                "visible_outcome": 91,
                "gameplay_context": 80,
                "continuity": 82,
            },
            "kill_confidence": 0.98,
        }
        teammate = normalize_pov_assessment({
            **common,
            "kill_attribution": "teammate_kill",
            "kill_rationale": "An allied hero elsewhere secures the elimination.",
        })
        global_event = normalize_pov_assessment({
            **common,
            "classification": "unrelated_global_event",
            "kill_attribution": "unrelated_global_kill",
            "kill_rationale": "A global announcement appears while the POV is elsewhere.",
        })

        self.assertEqual(teammate["kill_verdict"], "excluded")
        self.assertEqual(global_event["verdict"], "reject")
        self.assertEqual(global_event["kill_verdict"], "excluded")

    def test_player_kill_with_uncertain_or_weak_visual_outcome_needs_review(self):
        result = normalize_pov_assessment({
            "classification": "direct_combat",
            "confidence": 0.93,
            "score_breakdown": {
                "player_action": 90,
                "enemy_interaction": 88,
                "visible_outcome": 35,
                "gameplay_context": 78,
                "continuity": 70,
            },
            "kill_attribution": "player_kill",
            "kill_confidence": 0.91,
            "kill_rationale": "The model cannot verify that the enemy hero was eliminated by the POV hero.",
        })

        self.assertEqual(result["verdict"], "qualified")
        self.assertEqual(result["kill_verdict"], "needs_review")

    def test_player_combat_without_enemy_hero_kill_is_excluded_from_kill_selection(self):
        result = normalize_pov_assessment({
            "classification": "direct_combat",
            "confidence": 0.91,
            "score_breakdown": {
                "player_action": 90,
                "enemy_interaction": 85,
                "visible_outcome": 20,
                "gameplay_context": 80,
                "continuity": 80,
            },
            "kill_attribution": "player_combat_no_kill",
            "kill_confidence": 0.96,
            "kill_rationale": "The hero fights jungle monsters, but no enemy hero is eliminated.",
        })

        self.assertEqual(result["verdict"], "qualified")
        self.assertEqual(result["kill_verdict"], "excluded")

if __name__ == "__main__":
    unittest.main()
