"""Shared, game-aware candidate ranking for creative planning."""

from __future__ import annotations

import math
from typing import Any

POLICY_ID = "pov_outcome_priority"

_PRIORITY = {
    "player_kill": 0,
    "player_assist": 1,
    "support_player_assist": 0,
    "support_player_kill": 1,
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


def _is_verified_mlbb_support(pov: dict[str, Any]) -> bool:
    return (
        pov.get("game_profile") == "mlbb"
        and bool(str(pov.get("hero_name", "")).strip())
        and pov.get("hero_role") == "support"
        and _number(pov.get("hero_role_confidence")) >= 0.85
    )


def candidate_priority(candidate: dict[str, Any]) -> tuple[int, str]:
    """Classify a candidate, with assist-first priority for verified MLBB supports."""
    pov = candidate.get("pov_assessment")
    if (
        not isinstance(pov, dict)
        or pov.get("status") != "evaluated"
        or pov.get("verdict") != "qualified"
    ):
        return _PRIORITY["needs_review"], "needs_review"

    support_role = _is_verified_mlbb_support(pov)
    kill_verdict = pov.get("kill_verdict")
    if (
        support_role
        and kill_verdict == "confirmed_player_assist"
        and pov.get("support_assist_on_screen") is True
    ):
        # The POV evaluator only confirms these for supports when the same fight
        # and the controlled hero's contribution are visible on-screen.
        return _PRIORITY["support_player_assist"], "support_player_assist"
    if support_role and kill_verdict == "confirmed_player_kill":
        return _PRIORITY["support_player_kill"], "support_player_kill"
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
    if "support_player_assist" in tiers:
        return "mlbb_support_assists_first"
    if "player_kill" in tiers or "support_player_kill" in tiers:
        return "player_kills_first"
    if "player_assist" in tiers:
        return "player_assists_first"
    return "qualified_pov_highlights"
