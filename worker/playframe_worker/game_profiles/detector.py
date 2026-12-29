from __future__ import annotations

import re
from typing import Any

from .base import GameProfile
from .registry import GAME_PROFILES, get_game_profile, resolve_profile_id


def normalize_ocr_text(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", str(text or "").upper()).strip()


def detect_game_profile(ocr_samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Conservatively identify a title from explicit branding visible in sampled OCR."""
    corpus = " ".join(
        normalize_ocr_text(str(sample.get("text", "")))
        for sample in ocr_samples
        if isinstance(sample, dict)
    )
    matches: list[tuple[float, str, list[str]]] = []
    for profile in GAME_PROFILES.values():
        if profile.profile_id == "generic":
            continue
        found = [
            label for label, pattern, _weight in profile.identification_patterns
            if re.search(pattern, corpus, flags=re.IGNORECASE)
        ]
        if found:
            score = max(
                weight for label, _pattern, weight in profile.identification_patterns
                if label in found
            )
            matches.append((score, profile.profile_id, found))

    if not matches:
        return {
            "method": "auto",
            "resolved_profile": "generic",
            "confidence": 0.0,
            "matched_signatures": [],
            "reason": "No unambiguous game title was visible in sampled OCR; generic analysis was selected.",
        }

    matches.sort(key=lambda item: (-item[0], item[1]))
    score, profile_id, found = matches[0]
    return {
        "method": "auto",
        "resolved_profile": profile_id,
        "confidence": round(score, 3),
        "matched_signatures": found,
        "reason": "A supported game's explicit title or abbreviation was visible in sampled OCR.",
    }


def resolve_game_profile(
    requested_profile: str | None,
    ocr_samples: list[dict[str, Any]],
) -> tuple[GameProfile, dict[str, Any]]:
    requested = str(requested_profile or "auto").strip().lower()
    if resolve_profile_id(requested) == "auto":
        detection = detect_game_profile(ocr_samples)
        return get_game_profile(detection["resolved_profile"]), {
            **detection,
            "requested_profile": requested,
        }

    profile_id = resolve_profile_id(requested)
    if profile_id:
        profile = get_game_profile(profile_id)
        return profile, {
            "method": "manual",
            "requested_profile": requested,
            "resolved_profile": profile.profile_id,
            "confidence": 1.0,
            "matched_signatures": [],
            "reason": "The profile was explicitly selected by the operator or source configuration.",
        }

    return get_game_profile("generic"), {
        "method": "fallback",
        "requested_profile": requested,
        "resolved_profile": "generic",
        "confidence": 0.0,
        "matched_signatures": [],
        "reason": "The requested profile is not registered; generic analysis was selected.",
    }


def extract_events_from_text(
    text: str,
    timestamp_seconds: float,
    profile: GameProfile,
    seen: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    normalized = normalize_ocr_text(text)
    last_seen = seen if seen is not None else {}
    events: list[dict[str, Any]] = []
    for label, pattern, weight in profile.event_patterns:
        if not re.search(pattern, normalized, flags=re.IGNORECASE):
            continue
        if timestamp_seconds - last_seen.get(label, -10_000.0) < 9.0:
            continue
        last_seen[label] = timestamp_seconds
        events.append({
            "timestamp_seconds": round(max(0.0, timestamp_seconds), 2),
            "label": label,
            "weight": weight,
            "game_profile": profile.profile_id,
            "text": normalized[:220],
        })
    return events


def extract_profile_events(
    ocr_samples: list[dict[str, Any]],
    profile: GameProfile,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    seen: dict[str, float] = {}
    for sample in ocr_samples:
        if not isinstance(sample, dict):
            continue
        try:
            timestamp = max(0.0, float(sample.get("timestamp_seconds", 0.0)))
        except (TypeError, ValueError):
            continue
        events.extend(
            extract_events_from_text(str(sample.get("text", "")), timestamp, profile, seen)
        )
    return sorted(events, key=lambda event: event["timestamp_seconds"])[:120]
