from __future__ import annotations

import re
from typing import Any


PROFILE_NAMES = {
    "auto": "Auto detect",
    "mlbb": "Mobile Legends: Bang Bang",
    "codm": "Call of Duty: Mobile",
    "world_war_z": "World War Z",
    "left_4_dead_2": "Left 4 Dead 2",
    "generic": "Generic gameplay",
}

# A profile can provide OCR event rules, creative priorities, and an honest
# statement about detector coverage. A profile is not a promise that every
# event can be recognized from sampled OCR.
PROFILE_GUIDANCE = {
    "mlbb": (
        "Prioritize corroborated kill announcements, especially Maniac and Savage, "
        "then team-fight and objective moments supported by audio or scene evidence. "
        "Do not infer a hero, skill, or objective from a generic activity peak."
    ),
    "codm": (
        "Prioritize OCR-supported headshots, kill-confirmed events, scorestreaks, "
        "multi-kills, and objective moments. Treat generic double/triple-kill wording "
        "as weaker evidence unless another CODM-specific cue supports it."
    ),
    "world_war_z": (
        "Use only the available generic scene-change and audio-activity evidence to "
        "find intense sequences. This profile does not yet identify horde density, "
        "special zombies, or swarm size; never claim those details without evidence."
    ),
    "left_4_dead_2": (
        "Prioritize OCR-supported special-infected names, rescue/revive cues, and "
        "incapacitation signals. Treat a detected infected name as a cue, not proof "
        "that the player fought or defeated that infected."
    ),
    "generic": (
        "Prioritize distinct moments where audio activity and scene changes support "
        "each other. Avoid assigning game-specific actions, enemies, weapons, or outcomes."
    ),
}

# Each tuple is (label, regex, confidence weight, distinctive auto-detection cue).
# Generic labels such as VICTORY are deliberately not used to classify a game.
PROFILE_EVENT_RULES: dict[str, tuple[tuple[str, str, float, bool], ...]] = {
    "mlbb": (
        ("SAVAGE", r"\\bSAVAGE\\b", 0.99, True),
        ("MANIAC", r"\\bMANIAC\\b", 0.96, True),
        ("GODLIKE", r"\\bGODLIKE\\b", 0.88, True),
        ("LEGENDARY", r"\\bLEGENDARY\\b", 0.84, True),
        ("TRIPLE KILL", r"\\bTRIPLE\\s+KILL\\b", 0.84, False),
        ("WIPED OUT", r"\\bWIPED\\s+OUT\\b", 0.82, True),
        ("KILLING SPREE", r"\\bKILLING\\s+SPREE\\b", 0.76, False),
        ("DOUBLE KILL", r"\\bDOUBLE\\s+KILL\\b", 0.72, False),
        ("SHUT DOWN", r"\\bSHUT\\s+DOWN\\b", 0.70, False),
        ("FIRST BLOOD", r"\\bFIRST\\s+BLOOD\\b", 0.66, False),
        ("HAS SLAIN", r"\\bHAS\\s+SLAIN\\b", 0.57, True),
        ("VICTORY", r"\\bVICTORY\\b", 0.42, False),
        ("DEFEAT", r"\\bDEFEAT\\b", 0.38, False),
    ),
    "codm": (
        ("KILL CONFIRMED", r"\\bKILL\\s+CONFIRMED\\b", 0.90, True),
        ("KINGSLAYER", r"\\bKINGSLAYER\\b", 0.88, True),
        ("HEADSHOT", r"\\bHEAD\\s?SHOT\\b", 0.84, True),
        ("NUKED", r"\\bNUKED\\b", 0.94, True),
        ("LONG SHOT", r"\\bLONG\\s+SHOT\\b", 0.76, True),
        ("BRUTAL", r"\\bBRUTAL\\b", 0.78, True),
        ("UNSTOPPABLE", r"\\bUNSTOPPABLE\\b", 0.80, True),
        ("MULTI KILL", r"\\bMULTI\\s+KILL\\b", 0.82, False),
        ("TRIPLE KILL", r"\\bTRIPLE\\s+KILL\\b", 0.68, False),
        ("DOUBLE KILL", r"\\bDOUBLE\\s+KILL\\b", 0.60, False),
        ("FIRST BLOOD", r"\\bFIRST\\s+BLOOD\\b", 0.52, False),
        ("VICTORY", r"\\bVICTORY\\b", 0.42, False),
        ("DEFEAT", r"\\bDEFEAT\\b", 0.38, False),
    ),
    "left_4_dead_2": (
        ("TANK", r"\\bTANK\\b", 0.82, True),
        ("SMOKER", r"\\bSMOKER\\b", 0.88, True),
        ("BOOMER", r"\\bBOOMER\\b", 0.86, True),
        ("HUNTER", r"\\bHUNTER\\b", 0.84, True),
        ("WITCH", r"\\bWITCH\\b", 0.80, True),
        ("SPITTER", r"\\bSPITTER\\b", 0.88, True),
        ("JOCKEY", r"\\bJOCKEY\\b", 0.88, True),
        ("CHARGER", r"\\bCHARGER\\b", 0.88, True),
        ("INCAPACITATED", r"\\bINCAPACITATED\\b", 0.82, True),
        ("REVIVED", r"\\bREVIVED\\b", 0.72, False),
        ("RESCUED", r"\\bRESCUED\\b", 0.68, False),
    ),
    # World War Z's horde and special-zombie recognition needs visual/audio
    # models and labelled footage. OCR-only rules would imply coverage we do
    # not have, so this profile intentionally uses generic activity evidence.
    "world_war_z": (),
    "generic": (),
}


ALIASES = {
    "auto": "auto",
    "mlbb": "mlbb",
    "mobile_legends": "mlbb",
    "mobile_legends_bang_bang": "mlbb",
    "codm": "codm",
    "call_of_duty_mobile": "codm",
    "call_of_duty_m": "codm",
    "world_war_z": "world_war_z",
    "wwz": "world_war_z",
    "left_4_dead_2": "left_4_dead_2",
    "l4d2": "left_4_dead_2",
    "generic": "generic",
}


def normalize_game_profile(value: str | None) -> str:
    key = (value or "auto").strip().lower().replace("-", "_").replace(" ", "_")
    return ALIASES.get(key, "generic")


def normalize_ocr_text(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", (text or "").upper()).strip()


def extract_profile_events(
    profile_id: str,
    text: str,
    timestamp_seconds: float,
    seen: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    profile = normalize_game_profile(profile_id)
    if profile == "auto":
        return []
    normalized = normalize_ocr_text(text)
    last_seen = seen if seen is not None else {}
    events: list[dict[str, Any]] = []
    for label, pattern, weight, _distinctive in PROFILE_EVENT_RULES.get(profile, ()):
        if not re.search(pattern, normalized):
            continue
        key = f"{profile}:{label}"
        if timestamp_seconds - last_seen.get(key, -10_000.0) < 9.0:
            continue
        last_seen[key] = timestamp_seconds
        events.append({
            "timestamp_seconds": round(max(0.0, timestamp_seconds), 2),
            "label": label,
            "weight": weight,
            "text": normalized[:220],
            "game_profile": profile,
        })
    return events


def detect_game_profile(ocr_samples: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Resolve only when sampled OCR contains a distinctive profile signature."""
    scores: dict[str, float] = {}
    labels_by_profile: dict[str, set[str]] = {}
    for sample in ocr_samples:
        text = normalize_ocr_text(str(sample.get("text") or ""))
        if not text:
            continue
        for profile, rules in PROFILE_EVENT_RULES.items():
            for label, pattern, weight, distinctive in rules:
                if not distinctive or not re.search(pattern, text):
                    continue
                labels = labels_by_profile.setdefault(profile, set())
                if label not in labels:
                    labels.add(label)
                    scores[profile] = scores.get(profile, 0.0) + weight

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    if not ranked:
        return "generic", {"method": "generic_fallback", "scores": {}, "matched_labels": {}}

    winner, winning_score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    # Require one strong distinct cue and separation from other games. If two
    # profiles compete, keep the result generic instead of guessing.
    if winning_score < 0.82 or (runner_up > 0 and winning_score - runner_up < 0.20):
        return "generic", {
            "method": "ambiguous_or_weak_ocr_fallback",
            "scores": scores,
            "matched_labels": {key: sorted(value) for key, value in labels_by_profile.items()},
        }
    return winner, {
        "method": "distinctive_ocr_signature",
        "scores": scores,
        "matched_labels": {key: sorted(value) for key, value in labels_by_profile.items()},
    }


def extract_mlbb_events(
    text: str,
    timestamp_seconds: float,
    seen: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Backward-compatible MLBB event helper retained for existing tests."""
    return extract_profile_events("mlbb", text, timestamp_seconds, seen)
