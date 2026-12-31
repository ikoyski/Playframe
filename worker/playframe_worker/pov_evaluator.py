from __future__ import annotations

import base64
import json
import logging
import math
import os
from pathlib import Path
from typing import Any, Callable

import requests


logger = logging.getLogger(__name__)

CLASSIFICATIONS = {
    "direct_combat",
    "relevant_setup",
    "relevant_observation",
    "inactive_traversal",
    "unrelated_global_event",
    "unclear",
}
REJECT_CLASSIFICATIONS = {"inactive_traversal", "unrelated_global_event"}
QUALIFIED_CLASSIFICATIONS = {"direct_combat", "relevant_setup"}
DEFAULT_MAX_EVALUATIONS = 12
DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_MAX_OUTPUT_TOKENS = 1024
FRAME_TARGET_OFFSETS = (2.0, -4.0, 0.0, 4.0, -2.0)
KILL_ATTRIBUTIONS = {
    "player_kill",
    "player_assist",
    "player_combat_no_kill",
    "teammate_kill",
    "unrelated_global_kill",
    "unclear",
}
KILL_CONFIDENCE_THRESHOLD = 0.85


def _normalize_kill_attribution(
    payload: dict[str, Any],
    classification: str,
    pov_verdict: str,
    score_breakdown: dict[str, int],
    *,
    game_profile: str = "generic",
    hero_name: str = "",
    hero_role: str = "unknown",
    hero_role_confidence: float = 0.0,
) -> dict[str, Any]:
    """Require strong POV, interaction and outcome evidence before confirming a player kill."""
    attribution = str(payload.get("kill_attribution", "unclear")).strip().lower()
    if attribution not in KILL_ATTRIBUTIONS:
        attribution = "unclear"
    confidence = _bounded_number(payload.get("kill_confidence"), 0.0, 1.0, 0.0)
    rationale = str(payload.get("kill_rationale", "")).strip()[:240]
    raw_evidence = payload.get("kill_evidence", [])
    if not isinstance(raw_evidence, list):
        raw_evidence = []
    evidence = [
        str(item).strip()[:120]
        for item in raw_evidence
        if isinstance(item, (str, int, float)) and str(item).strip()
    ][:4]

    player_action = score_breakdown.get("player_action", -1)
    enemy_interaction = score_breakdown.get("enemy_interaction", -1)
    visible_outcome = score_breakdown.get("visible_outcome", -1)
    confirmed_base = (
        confidence >= KILL_CONFIDENCE_THRESHOLD
        and pov_verdict == "qualified"
        and classification == "direct_combat"
        and bool(score_breakdown)
    )

    if attribution == "player_kill":
        confirmed = (
            confirmed_base
            and player_action >= 75
            and enemy_interaction >= 65
            and visible_outcome >= 70
        )
        verdict = "confirmed_player_kill" if confirmed else "needs_review"
    elif attribution == "player_assist":
        confirmed = (
            confirmed_base
            and player_action >= 65
            and enemy_interaction >= 60
            and visible_outcome >= 55
        )
        mlbb_support = (
            game_profile == "mlbb"
            and bool(hero_name)
            and hero_role == "support"
            and hero_role_confidence >= 0.85
        )
        if mlbb_support:
            # Support healing, shielding, peel and control can be "relevant_setup";
            # they still need strong action/interaction/outcome scores and visible proof.
            support_base = (
                confidence >= KILL_CONFIDENCE_THRESHOLD
                and pov_verdict == "qualified"
                and classification in {"direct_combat", "relevant_setup"}
                and bool(score_breakdown)
            )
            visible_support_contribution = payload.get("support_assist_on_screen") is True
            confirmed = (
                support_base
                and player_action >= 65
                and enemy_interaction >= 60
                and visible_outcome >= 55
                and visible_support_contribution
            )
            if payload.get("support_assist_on_screen") is False and confidence >= 0.75:
                verdict = "excluded"
            else:
                verdict = "confirmed_player_assist" if confirmed else "needs_review"
        else:
            verdict = "confirmed_player_assist" if confirmed else "needs_review"
    elif attribution in {"player_combat_no_kill", "teammate_kill", "unrelated_global_kill"}:
        verdict = "excluded" if confidence >= 0.75 else "needs_review"
    else:
        verdict = "needs_review"

    return {
        "kill_attribution": attribution,
        "kill_verdict": verdict,
        "kill_confidence": round(confidence, 3),
        "kill_rationale": rationale or "The model did not provide enough evidence to attribute an enemy elimination to the recorded player.",
        "kill_evidence": evidence,
    }


def _bounded_number(value: Any, minimum: float, maximum: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(minimum, min(maximum, number))


def normalize_pov_assessment(
    payload: dict[str, Any],
    game_profile: str = "generic",
) -> dict[str, Any]:
    """Normalize a vision-model response and calculate a deterministic weighted POV score."""
    classification = str(payload.get("classification", "unclear")).strip().lower()
    if classification not in CLASSIFICATIONS:
        classification = "unclear"

    confidence = _bounded_number(payload.get("confidence"), 0.0, 1.0, 0.0)
    default_scores = {
        "direct_combat": 92,
        "relevant_setup": 78,
        "relevant_observation": 58,
        "inactive_traversal": 8,
        "unrelated_global_event": 0,
        "unclear": 35,
    }
    weights = {
        "player_action": 0.35,
        "enemy_interaction": 0.25,
        "visible_outcome": 0.20,
        "gameplay_context": 0.15,
        "continuity": 0.05,
    }
    raw_breakdown = payload.get("score_breakdown")
    score_breakdown: dict[str, int] = {}
    if isinstance(raw_breakdown, dict) and all(key in raw_breakdown for key in weights):
        score_breakdown = {
            key: int(round(_bounded_number(raw_breakdown.get(key), 0.0, 100.0, 0.0)))
            for key in weights
        }
        score = int(round(sum(score_breakdown[key] * weight for key, weight in weights.items())))
    else:
        # Keep compatibility with local models that return only the aggregate score.
        score = int(round(_bounded_number(
            payload.get("pov_score"), 0.0, 100.0, float(default_scores[classification])
        )))

    rationale = str(payload.get("rationale", "")).strip()[:280]
    hero_name = str(payload.get("hero_name", "")).strip()[:64]
    hero_role = str(payload.get("hero_role", "unknown")).strip().lower()
    if hero_role not in {"tank", "fighter", "assassin", "mage", "marksman", "support", "unknown"}:
        hero_role = "unknown"
    if game_profile != "mlbb":
        hero_name = ""
        hero_role = "unknown"
    hero_role_confidence = _bounded_number(payload.get("hero_role_confidence"), 0.0, 1.0, 0.0)
    if not hero_name or hero_role == "unknown":
        hero_role_confidence = 0.0
    support_assist_on_screen = payload.get("support_assist_on_screen")
    if not isinstance(support_assist_on_screen, bool):
        support_assist_on_screen = None
    support_assist_evidence = payload.get("support_assist_evidence", [])
    if not isinstance(support_assist_evidence, list):
        support_assist_evidence = []
    support_assist_evidence = [
        str(item).strip()[:120]
        for item in support_assist_evidence
        if isinstance(item, (str, int, float)) and str(item).strip()
    ][:4]
    evidence = payload.get("visible_evidence", [])
    if not isinstance(evidence, list):
        evidence = []
    evidence = [
        str(item).strip()[:120]
        for item in evidence
        if isinstance(item, (str, int, float)) and str(item).strip()
    ][:5]

    if classification in REJECT_CLASSIFICATIONS and confidence >= 0.65:
        verdict = "reject"
        score = min(score, 20)
        if score_breakdown:
            score_breakdown = {key: min(value, 20) for key, value in score_breakdown.items()}
    elif classification in QUALIFIED_CLASSIFICATIONS and confidence >= 0.65 and score >= 65:
        verdict = "qualified"
    else:
        verdict = "needs_review"

    kill_assessment = _normalize_kill_attribution(
        payload,
        classification,
        verdict,
        score_breakdown,
        game_profile=game_profile,
        hero_name=hero_name,
        hero_role=hero_role,
        hero_role_confidence=hero_role_confidence,
    )
    return {
        "status": "evaluated",
        "game_profile": game_profile,
        "hero_name": hero_name or None,
        "hero_role": hero_role,
        "hero_role_confidence": round(hero_role_confidence, 3),
        "support_assist_on_screen": support_assist_on_screen,
        "support_assist_evidence": support_assist_evidence,
        "classification": classification,
        "verdict": verdict,
        "score": score,
        "score_breakdown": score_breakdown,
        "confidence": round(confidence, 3),
        "rationale": rationale or "The vision model did not provide a usable explanation.",
        "visible_evidence": evidence,
        **kill_assessment,
    }

def _unverified_assessment(status: str, rationale: str) -> dict[str, Any]:
    return {
        "status": status,
        "classification": "unclear",
        "verdict": "unverified",
        "score": None,
        "confidence": None,
        "rationale": rationale[:280],
        "visible_evidence": [],
        "kill_attribution": "unclear",
        "kill_verdict": "needs_review",
        "kill_confidence": None,
        "kill_rationale": rationale[:240],
        "kill_evidence": [],
    }


def _candidate_frame_payload(
    candidate: dict[str, Any],
    frames: list[Path],
    interval_seconds: float,
) -> list[str]:
    if not frames:
        return []

    start = _bounded_number(candidate.get("start_seconds"), 0.0, 1e12, 0.0)
    end = _bounded_number(candidate.get("end_seconds"), start, 1e12, start)
    peak = _bounded_number(candidate.get("peak_seconds"), start, end, start)
    targets = (
        start + FRAME_TARGET_OFFSETS[0],
        max(start, peak + FRAME_TARGET_OFFSETS[1]),
        peak,
        min(end, peak + FRAME_TARGET_OFFSETS[3]),
        max(start, end + FRAME_TARGET_OFFSETS[4]),
    )

    selected: list[Path] = []
    for timestamp in targets:
        index = int(round(timestamp / max(interval_seconds, 0.1)))
        index = max(0, min(len(frames) - 1, index))
        frame = frames[index]
        if frame not in selected:
            selected.append(frame)

    images: list[str] = []
    for frame in selected:
        try:
            images.append(base64.b64encode(frame.read_bytes()).decode("ascii"))
        except OSError:
            continue
    return images


def _vision_prompt(candidate: dict[str, Any], game_profile: str = "generic") -> str:
    duration = max(
        0.0,
        float(candidate.get("end_seconds", 0.0)) - float(candidate.get("start_seconds", 0.0)),
    )
    game_context = ""
    if game_profile == "mlbb":
        game_context = (
            "The detected game profile is Mobile Legends: Bang Bang (MLBB). Read this as a MOBA match. "
            "Identify the recorded player's controlled hero from visible hero appearance, portrait or skill kit; "
            "return hero_name only when reasonably identifiable, otherwise 'unknown'. Return hero_role as exactly "
            "one of tank, fighter, assassin, mage, marksman, support or unknown, with confidence from 0 to 1. "
            "Do not call a hero support merely because it stands near allies; use hero identity and visible kit. "
            "For a support hero, a player_assist is valid only when that controlled support hero is visibly on the "
            "main playfield in the same fight and a contribution such as damage, crowd control, healing, shielding "
            "or peel is visible in the chronological samples and directly connected to the ally's elimination. "
            "Set support_assist_on_screen true only when both the fight and support contribution are visible; set "
            "it false when the kill/assist happens elsewhere or is only a minimap, kill-feed, scoreboard or banner "
            "event; use null when evidence is unclear. Never infer an assist from a global announcement. "
        )
    return (
        "You are a strict gameplay point-of-view (POV) footage reviewer for any game genre, including "
        "competitive multiplayer, cooperative PvE, survival, shooters, action games and other gameplay. "
        "The attached images are chronological samples from one continuous candidate clip. "
        f"Candidate duration: {duration:.1f} seconds. "
        + game_context
        + "Evaluate ONLY what is visibly happening in the main playable scene from the recorded player's camera. "
        "Identify the player-controlled character, hero, unit or viewpoint before judging participation. "
        "Do not use the minimap, kill feed, scoreboard, announcer banner, global event text, team notification "
        "or HUD-only result as proof that the recorded player participated. A global kill or objective announcement "
        "can describe an event elsewhere while this POV is doing something unrelated. "
        "Only credit an attack, ability, damage exchange, pursuit, rescue, objective action or enemy elimination "
        "to the player when the same controlled character is visibly involved in the sampled sequence. "
        "An ally or teammate fighting elsewhere does not make this a player highlight. "
        "If the controlled character or its participation cannot be identified reliably, choose relevant_observation "
        "or unclear rather than direct_combat. Do not infer off-screen actions or outcomes. "
        "Separately attribute hostile-entity eliminations using the entire chronological sequence. Return exactly one "
        "kill_attribution: player_kill (the controlled player visibly causes an enemy/hostile entity to be eliminated), "
        "player_assist (the controlled player visibly contributes to an elimination but an ally or teammate is the "
        "confirmed finisher), player_combat_no_kill (the player visibly fights or engages enemies but no enemy "
        "elimination is shown), teammate_kill (another player/ally secures an elimination without visible contribution "
        "from the recorded player), unrelated_global_kill (a global announcement/feed reports an elimination away "
        "from the POV), or unclear. This applies to enemy heroes, opposing players, hostile NPCs, special enemies "
        "and other combatants appropriate to the game; do not restrict it to hero-based games. "
        "Do not count ordinary objective progress, resource gathering, environmental destruction, scenery, minions "
        "or non-hostile objects as enemy eliminations. A global banner, kill-feed entry, scoreboard change or ally "
        "portrait is never sufficient by itself to call player_kill. Require visible continuity between the controlled "
        "player's engagement and the enemy's outcome. If the game mode has no visible kill/assist attribution, or "
        "sampled frames miss the decisive interaction or outcome, return unclear rather than guessing. "
        "Return kill_confidence from 0 to 1, a concise kill_rationale, and up to four short kill_evidence observations. "
        "Use exactly one classification: direct_combat (the controlled player visibly participates in combat), "
        "relevant_setup (meaningful visible pursuit, escape, rescue, defense, objective engagement or setup), "
        "relevant_observation (a clearly relevant nearby event is visible but player participation is uncertain), "
        "inactive_traversal (ordinary movement, looting, farming, waiting or inactivity without meaningful engagement), "
        "unrelated_global_event (global UI suggests an event but the visible POV is unrelated), "
        "or unclear (images do not provide enough evidence). "
        "Score these five dimensions from 0 to 100: player_action, enemy_interaction, visible_outcome, gameplay_context, continuity. "
        "The deterministic aggregate weights are player_action 35%, enemy_interaction 25%, visible_outcome 20%, "
        "gameplay_context 15%, continuity 5%. Return the five values in score_breakdown, plus confidence from 0 to 1, "
        "a concise factual rationale, and up to five short observations of visible evidence. Be conservative: "
        "uncertain participation is not direct combat and uncertain eliminations are not player kills. "
        'Return only JSON with keys "classification", "score_breakdown", "confidence", "rationale", '
        '"visible_evidence", "kill_attribution", "kill_confidence", "kill_rationale", "kill_evidence", '
        '"hero_name", "hero_role", "hero_role_confidence", "support_assist_on_screen", "support_assist_evidence". '
        "When no hero-role assessment applies, use hero_name unknown, hero_role unknown, confidence 0 and null for support_assist_on_screen."
    )


def evaluate_candidate_pov(
    candidates: list[dict[str, Any]],
    frames: list[Path],
    interval_seconds: float,
    progress: Callable[[int, str], None] | None = None,
    game_profile: str = "generic",
) -> dict[str, Any]:
    """Evaluate candidate clips with a locally hosted Ollama vision model.

    No frame is sent to OpenRouter or another creative-planning provider. Configure
    PLAYFRAME_POV_VISION_URL and PLAYFRAME_POV_VISION_MODEL to point to a trusted
    local Ollama endpoint and an installed vision-capable model.
    """
    reporter = progress or (lambda _percent, _message: None)
    endpoint = os.getenv("PLAYFRAME_POV_VISION_URL", "").strip()
    model = os.getenv("PLAYFRAME_POV_VISION_MODEL", "").strip()
    if not endpoint or not model:
        for candidate in candidates:
            candidate["pov_assessment"] = _unverified_assessment(
                "not_configured",
                "Local POV vision is not configured; global HUD/audio signals cannot prove that this POV is relevant.",
            )
        return {
            "provider": "local_ollama",
            "status": "not_configured",
            "model": None,
            "evaluated_count": 0,
            "qualified_count": 0,
            "rejected_count": 0,
            "unverified_count": len(candidates),
            "player_kill_count": 0,
            "player_assist_count": 0,
            "kill_excluded_count": 0,
            "kill_unverified_count": len(candidates),
        }

    try:
        max_evaluations = int(os.getenv("PLAYFRAME_POV_MAX_CANDIDATES", str(DEFAULT_MAX_EVALUATIONS)))
    except ValueError:
        max_evaluations = DEFAULT_MAX_EVALUATIONS
    max_evaluations = max(1, min(max_evaluations, 30))
    try:
        timeout = int(os.getenv("PLAYFRAME_POV_VISION_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS
    timeout = max(10, min(timeout, 240))
    try:
        max_output_tokens = int(os.getenv(
            "PLAYFRAME_POV_VISION_MAX_TOKENS", str(DEFAULT_MAX_OUTPUT_TOKENS)
        ))
    except ValueError:
        max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS
    max_output_tokens = max(256, min(max_output_tokens, 4096))

    ranked = sorted(
        candidates,
        key=lambda item: (
            -_bounded_number(item.get("confidence"), 0.0, 1.0, 0.0),
            float(item.get("start_seconds", 0.0)),
        ),
    )
    to_evaluate = {str(item.get("candidate_id")) for item in ranked[:max_evaluations]}
    evaluated = qualified = rejected = unverified = 0
    player_kill_count = player_assist_count = kill_excluded_count = kill_unverified_count = 0

    for index, candidate in enumerate(candidates, start=1):
        candidate_id = str(candidate.get("candidate_id", ""))
        if candidate_id not in to_evaluate:
            candidate["pov_assessment"] = _unverified_assessment(
                "not_evaluated",
                "Candidate was outside the configured local-vision evaluation limit; it remains unverified.",
            )
            unverified += 1
            kill_unverified_count += 1
            continue

        images = _candidate_frame_payload(candidate, frames, interval_seconds)
        if not images:
            candidate["pov_assessment"] = _unverified_assessment(
                "no_frames",
                "No usable sampled frames were available for this candidate.",
            )
            unverified += 1
            kill_unverified_count += 1
            continue

        try:
            response = requests.post(
                endpoint,
                json={
                    "model": model,
                    "prompt": _vision_prompt(candidate, game_profile),
                    "images": images,
                    "stream": False,
                    "format": "json",
                    "options": {
                        "temperature": 0.1,
                        "num_predict": max_output_tokens,
                        "num_ctx": 8192,
                    },
                },
                timeout=timeout,
            )
            response.raise_for_status()
            body = response.json()
            raw_text = body.get("response", "") if isinstance(body, dict) else ""
            decoded = json.loads(raw_text) if isinstance(raw_text, str) else {}
            if not isinstance(decoded, dict):
                raise ValueError("Vision model response was not a JSON object")
            assessment = normalize_pov_assessment(decoded, game_profile=game_profile)
            candidate["pov_assessment"] = assessment
            evaluated += 1
            if assessment["kill_verdict"] == "confirmed_player_kill":
                player_kill_count += 1
            elif assessment["kill_verdict"] == "confirmed_player_assist":
                player_assist_count += 1
            elif assessment["kill_verdict"] == "excluded":
                kill_excluded_count += 1
            else:
                kill_unverified_count += 1
            if assessment["verdict"] == "qualified":
                qualified += 1
            elif assessment["verdict"] == "reject":
                rejected += 1
            else:
                unverified += 1
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            detail = str(exc).strip()
            if isinstance(exc, requests.HTTPError) and exc.response is not None:
                response_detail = exc.response.text.strip()
                if response_detail:
                    detail = f"HTTP {exc.response.status_code}: {response_detail[:240]}"
                else:
                    detail = f"HTTP {exc.response.status_code}"
            elif isinstance(exc, json.JSONDecodeError):
                detail = f"Invalid model JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
            detail = (detail or type(exc).__name__)[:240]
            logger.warning(
                "Local POV vision failed for candidate %s using model %s: %s: %s",
                candidate_id,
                model,
                type(exc).__name__,
                detail,
            )
            candidate["pov_assessment"] = _unverified_assessment(
                "failed",
                f"Local POV vision failed ({type(exc).__name__}: {detail}); it remains unverified.",
            )
            unverified += 1
            kill_unverified_count += 1

        reporter(
            88 + int(7 * (index / max(len(candidates), 1))),
            f"Evaluating player POV ({index}/{len(candidates)} candidates)",
        )

    return {
        "provider": "local_ollama",
        "status": "complete" if unverified == 0 else ("partial" if evaluated else "unavailable"),
        "model": model,
        "evaluated_count": evaluated,
        "qualified_count": qualified,
        "rejected_count": rejected,
        "unverified_count": unverified,
        "player_kill_count": player_kill_count,
        "player_assist_count": player_assist_count,
        "kill_excluded_count": kill_excluded_count,
        "kill_unverified_count": kill_unverified_count,
    }
