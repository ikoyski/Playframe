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
              score=80, confidence=0.8, start=0, game_profile="generic",
              hero_name="", hero_role="unknown", hero_role_confidence=0.0,
              support_assist_on_screen=None):
    return {
        "candidate_id": candidate_id,
        "confidence": confidence,
        "start_seconds": start,
        "pov_assessment": {
            "status": status,
            "verdict": verdict,
            "kill_verdict": kill_verdict,
            "score": score,
            "game_profile": game_profile,
            "hero_name": hero_name,
            "hero_role": hero_role,
            "hero_role_confidence": hero_role_confidence,
            "support_assist_on_screen": support_assist_on_screen,
        },
    }


class SelectionPolicyTests(unittest.TestCase):
    def test_policy_is_game_agnostic_by_default_and_uses_three_priority_tiers(self):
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

    def test_verified_mlbb_support_assist_precedes_kill(self):
        support_assist = candidate(
            "support-assist", kill_verdict="confirmed_player_assist",
            game_profile="mlbb", hero_name="Angela", hero_role="support",
            hero_role_confidence=0.97, support_assist_on_screen=True,
        )
        support_kill = candidate(
            "support-kill", kill_verdict="confirmed_player_kill",
            game_profile="mlbb", hero_name="Angela", hero_role="support",
            hero_role_confidence=0.97,
        )
        self.assertEqual(candidate_priority(support_assist), (0, "support_player_assist"))
        self.assertEqual(candidate_priority(support_kill), (1, "support_player_kill"))
        self.assertEqual(
            [item["candidate_id"] for item in sorted([support_kill, support_assist], key=candidate_sort_key)],
            ["support-assist", "support-kill"],
        )
        self.assertEqual(
            outcome_priority_mode([support_kill, support_assist]),
            "mlbb_support_assists_first",
        )

    def test_mlbb_support_assist_without_on_screen_confirmation_does_not_get_exception(self):
        off_screen = candidate(
            "off-screen-assist", kill_verdict="confirmed_player_assist",
            game_profile="mlbb", hero_name="Angela", hero_role="support",
            hero_role_confidence=0.97, support_assist_on_screen=False,
        )
        self.assertEqual(candidate_priority(off_screen), (1, "player_assist"))

    def test_unidentified_or_non_support_mlbb_hero_keeps_kill_first_priority(self):
        kill = candidate("kill", kill_verdict="confirmed_player_kill", game_profile="mlbb",
                         hero_name="Layla", hero_role="marksman", hero_role_confidence=0.98)
        assist = candidate("assist", kill_verdict="confirmed_player_assist", game_profile="mlbb",
                           hero_name="Layla", hero_role="marksman", hero_role_confidence=0.98)
        self.assertLess(candidate_priority(kill)[0], candidate_priority(assist)[0])
        unknown_support = candidate(
            "unknown-support", kill_verdict="confirmed_player_assist",
            game_profile="mlbb", hero_name="", hero_role="support",
            hero_role_confidence=0.98, support_assist_on_screen=True,
        )
        self.assertEqual(candidate_priority(unknown_support), (1, "player_assist"))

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
