import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.selection_policy import (
    POLICY_ID,
    candidate_priority,
    candidate_sort_key,
    outcome_priority_mode,
)


def candidate(candidate_id, *, verdict="qualified", status="evaluated", kill_verdict="needs_review",
              score=80, confidence=0.8, start=0):
    return {
        "candidate_id": candidate_id,
        "confidence": confidence,
        "start_seconds": start,
        "pov_assessment": {
            "status": status,
            "verdict": verdict,
            "kill_verdict": kill_verdict,
            "score": score,
        },
    }


class SelectionPolicyTests(unittest.TestCase):
    def test_policy_is_game_agnostic_and_uses_three_priority_tiers(self):
        self.assertEqual(POLICY_ID, "pov_outcome_priority")
        self.assertEqual(candidate_priority(candidate("kill", kill_verdict="confirmed_player_kill")),
                         (0, "player_kill"))
        self.assertEqual(candidate_priority(candidate("assist", kill_verdict="confirmed_player_assist")),
                         (1, "player_assist"))
        self.assertEqual(candidate_priority(candidate("highlight")), (2, "pov_highlight"))
        self.assertEqual(candidate_priority(candidate("unverified", status="failed")),
                         (3, "needs_review"))

    def test_sorting_places_kills_before_assists_before_other_highlights(self):
        items = [
            candidate("highlight", score=99),
            candidate("assist", kill_verdict="confirmed_player_assist", score=70),
            candidate("kill", kill_verdict="confirmed_player_kill", score=66),
        ]
        self.assertEqual(
            [item["candidate_id"] for item in sorted(items, key=candidate_sort_key)],
            ["kill", "assist", "highlight"],
        )

    def test_ties_use_pov_score_then_source_confidence_then_time(self):
        items = [
            candidate("later", kill_verdict="confirmed_player_kill", score=90, confidence=0.9, start=20),
            candidate("earlier", kill_verdict="confirmed_player_kill", score=90, confidence=0.9, start=10),
            candidate("stronger", kill_verdict="confirmed_player_kill", score=95, confidence=0.7, start=30),
        ]
        self.assertEqual(
            [item["candidate_id"] for item in sorted(items, key=candidate_sort_key)],
            ["stronger", "earlier", "later"],
        )

    def test_malformed_numeric_evidence_does_not_break_sorting(self):
        malformed = candidate("malformed", kill_verdict="confirmed_player_kill")
        malformed["pov_assessment"]["score"] = "not-a-number"
        malformed["confidence"] = float("nan")
        items = [candidate("valid", kill_verdict="confirmed_player_kill", score=60), malformed]
        self.assertEqual(
            [item["candidate_id"] for item in sorted(items, key=candidate_sort_key)],
            ["valid", "malformed"],
        )

    def test_priority_mode_reflects_best_available_confirmed_outcome(self):
        self.assertEqual(outcome_priority_mode([
            candidate("assist", kill_verdict="confirmed_player_assist"),
            candidate("highlight"),
        ]), "player_assists_first")
        self.assertEqual(outcome_priority_mode([
            candidate("kill", kill_verdict="confirmed_player_kill"),
            candidate("assist", kill_verdict="confirmed_player_assist"),
        ]), "player_kills_first")
        self.assertEqual(outcome_priority_mode([candidate("highlight")]), "qualified_pov_highlights")


if __name__ == "__main__":
    unittest.main()
