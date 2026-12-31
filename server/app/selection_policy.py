"""Shared, game-agnostic candidate ranking for creative planning."""

from __future__ import annotations

import math
from typing import Any

POLICY_ID = "pov_outcome_priority"

_PRIORITY = {
    "player_kill": 0,
    "player_assist": 1,
    "pov_highlight": 2,
    "needs_review": 3,
}


def _number(value: Any) -> float:
    """Return a finite sort value; malformed evidence sorts last."""
    if isinstance(value, bool):
        return 0.0
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def candidate_priority(candidate: dict[str, Any]) -> tuple[int, str]:
    """Classify a candidate's selection tier without relying on its game profile."""
    pov = candidate.get("pov_assessment")
    if (
        not isinstance(pov, dict)
        or pov.get("status") != "evaluated"
        or pov.get("verdict") != "qualified"
    ):
        return _PRIORITY["needs_review"], "needs_review"

    kill_verdict = pov.get("kill_verdict")
    if kill_verdict == "confirmed_player_kill":
        return _PRIORITY["player_kill"], "player_kill"
    if kill_verdict == "confirmed_player_assist":
        return _PRIORITY["player_assist"], "player_assist"
    return _PRIORITY["pov_highlight"], "pov_highlight"


def candidate_sort_key(candidate: dict[str, Any]) -> tuple[int, float, float, float]:
    """Order by outcome tier, then POV strength, source confidence and source time."""
    tier, _ = candidate_priority(candidate)
    pov = candidate.get("pov_assessment")
    pov = pov if isinstance(pov, dict) else {}
    return (
        tier,
        -_number(pov.get("score")),
        -_number(candidate.get("confidence")),
        _number(candidate.get("start_seconds")),
    )


def outcome_priority_mode(candidates: list[dict[str, Any]]) -> str:
    """Describe the highest confirmed outcome tier available in the evidence."""
    tiers = {candidate_priority(item)[1] for item in candidates if isinstance(item, dict)}
    if "player_kill" in tiers:
        return "player_kills_first"
    if "player_assist" in tiers:
        return "player_assists_first"
    return "qualified_pov_highlights"
