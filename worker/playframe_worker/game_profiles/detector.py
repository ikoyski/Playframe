from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
from pathlib import Path
from typing import Any, Callable

import requests

logger = logging.getLogger(__name__)

SUPPORTED_VISUAL_PROFILES = {"mlbb", "codm", "world_war_z", "left_4_dead_2"}


from .base import GameProfile
from .registry import GAME_PROFILES, get_game_profile, resolve_profile_id


def normalize_ocr_text(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", str(text or "").upper()).strip()


def _has_corroborated_codm_ocr_signatures(found: list[str]) -> bool:
    """Require a recognizable CODM screen/medal combination without explicit branding."""
    matched = set(found)
    legacy_hud = {"SCORESTREAK", "OPERATOR SKILL", "KILL CONFIRMED", "LOADOUT", "ARMORY"}
    faction_screen = {"SPECIAL FORCES", "GUERRILLA SQUAD"}.issubset(matched)
    medal_sequence = (
        "ONE SHOT ONE KILL" in matched
        and bool(matched.intersection({"SAVIOR", "NORMAL KILL", "MINOR ASSIST"}))
    )
    multiplayer_lobby = (
        "SPAWN LOCATION" in matched
        and bool(matched.intersection({"FRONTLINE", "TEAM DEATHMATCH"}))
        and bool(matched.intersection({"CROSSFIRE", "CRASH"}))
    )
    return (
        faction_screen
        or medal_sequence
        or multiplayer_lobby
        or len(matched.intersection(legacy_hud)) >= 2
    )


def _generic_detection(reason: str, *, method: str = "auto", **extra: Any) -> dict[str, Any]:
    return {
        "method": method,
        "resolved_profile": "generic",
        "confidence": 0.0,
        "matched_signatures": [],
        "reason": reason,
        **extra,
    }


def detect_game_profile(ocr_samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Identify supported titles from branding or a corroborated set of game-specific HUD cues."""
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
        if not found:
            continue
        weights = {
            label: weight
            for label, _pattern, weight in profile.identification_patterns
        }
        strong = [label for label in found if weights.get(label, 0.0) >= 0.95]
        if profile.profile_id == "codm" and not strong and not _has_corroborated_codm_ocr_signatures(found):
            continue
        if strong:
            score = max(weights[label] for label in strong)
        elif len(found) >= 2:
            # Individual HUD phrases can be shared by other games; require multiple
            # distinct signals before allowing OCR alone to select a profile.
            score = min(0.94, sum(weights[label] for label in found) / len(found) + 0.04)
        else:
            continue
        matches.append((score, profile.profile_id, found))

    if not matches:
        return _generic_detection(
            "No supported game identity or corroborated game-specific HUD signatures were visible in sampled OCR."
        )

    matches.sort(key=lambda item: (-item[0], item[1]))
    if len(matches) > 1 and matches[0][0] - matches[1][0] < 0.08:
        return _generic_detection(
            "OCR evidence contained competing game-profile signatures; visual verification is required.",
            matched_signatures=matches[0][2],
            competing_profiles=[item[1] for item in matches[:3]],
        )

    score, profile_id, found = matches[0]
    return {
        "method": "auto",
        "resolved_profile": profile_id,
        "confidence": round(score, 3),
        "matched_signatures": found,
        "reason": (
            "A supported game's explicit title or abbreviation was visible in sampled OCR."
            if score >= 0.95
            else "Multiple game-specific HUD signatures agreed on the supported title."
        ),
    }


def detect_game_profile_from_frames(
    frames: list[Path],
    *,
    vision_request: Callable[[str, str, list[str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Use the selected Stage 3 provider as a conservative fallback for OCR detection."""
    endpoint = os.getenv("PLAYFRAME_POV_VISION_URL", "").strip()
    model = os.getenv("PLAYFRAME_POV_VISION_MODEL", "openbmb/minicpm-v4.7:1b").strip()
    if vision_request is None and (not endpoint or not model):
        return _generic_detection(
            "Local visual game detection is not configured; generic analysis was selected.",
            method="visual_unavailable",
        )
    if not frames:
        return _generic_detection(
            "No sampled frames were available for visual game detection.",
            method="visual_unavailable",
        )

    frame_count = len(frames)
    sample_count = min(5, frame_count)
    indices = (
        [0] if sample_count == 1
        else sorted({round(index * (frame_count - 1) / (sample_count - 1)) for index in range(sample_count)})
    )
    images: list[str] = []
    for index in indices:
        try:
            images.append(base64.b64encode(Path(frames[index]).read_bytes()).decode("ascii"))
        except OSError as exc:
            logger.warning("Unable to read frame for visual game detection: %s", exc)
    if not images:
        return _generic_detection(
            "Sampled frames could not be read for visual game detection.",
            method="visual_unavailable",
        )

    prompt = (
        "Classify the exact game shown in these chronological gameplay screenshots. "
        "Return one game_profile value: mlbb, codm, world_war_z, left_4_dead_2, or generic. "
        "CODM means Call of Duty: Mobile. Look for its mobile multiplayer HUD and its recognizable menus, "
        "modes, maps, medals, and faction screens. Useful CODM text cues include Frontline, Team Deathmatch, "
        "Spawn Location, Crash, Crossfire, One Shot One Kill, Savior, Minor Assist, Special Forces, and "
        "Guerrilla Squad. A combination of these labels with the mobile FPS HUD is strong CODM evidence; "
        "the title logo does not need to be visible. Do not choose CODM from a first-person view, weapon, "
        "crosshair, or touch controls alone because other mobile shooters share those features. "
        "MLBB is Mobile Legends: Bang Bang, a top-down MOBA with lanes, hero abilities, and MOBA HUD. "
        "World War Z is a third-person cooperative zombie shooter with large swarms and mission HUD. "
        "Left 4 Dead 2 is a first-person cooperative zombie shooter with its distinctive survivor and infected HUD. "
        "Do not confuse unsupported games or other MOBAs/shooters with these titles; use generic when evidence "
        "is weak or does not identify one of the supported games. "
        "Return confidence from 0 to 1 and at least two short, visible visual_evidence cues for a supported title. "
        'Return JSON only with keys "game_profile", "confidence", and "visual_evidence".'
    )
    try:
        provider_meta: dict[str, Any] = {}
        if vision_request is not None:
            provider_meta = vision_request("game_detection", prompt, images)
            decoded = provider_meta.get("result", provider_meta)
        else:
            try:
                timeout = int(os.getenv("PLAYFRAME_GAME_DETECTION_TIMEOUT_SECONDS", "120"))
            except ValueError:
                timeout = 120
            timeout = max(10, min(timeout, 180))
            response = requests.post(
                endpoint,
                json={
                    "model": model,
                    "prompt": prompt,
                    "images": images,
                    "stream": False,
                    "format": "json",
                    "options": {"temperature": 0.1, "num_predict": 384, "num_ctx": 8192},
                },
                timeout=timeout,
            )
            response.raise_for_status()
            body = response.json()
            raw_text = body.get("response", "") if isinstance(body, dict) else ""
            decoded = json.loads(raw_text) if isinstance(raw_text, str) else {}
        if not isinstance(decoded, dict):
            raise ValueError("Visual game detector did not return a JSON object")
        try:
            confidence = float(decoded.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if not math.isfinite(confidence):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        profile_id = resolve_profile_id(str(decoded.get("game_profile", "")))
        if profile_id not in SUPPORTED_VISUAL_PROFILES:
            return _generic_detection(
                "The selected vision model did not confidently identify one of the four supported games.",
                method="visual",
                visual_confidence=round(confidence, 3),
                vision_provider="openrouter" if vision_request is not None else "local_ollama",
                vision_model=provider_meta.get("model") if provider_meta else model,
                vision_usage=provider_meta.get("usage", {}) if provider_meta else {},
                vision_cache_hit=bool(provider_meta.get("cached")) if provider_meta else False,
                vision_request_count=0 if provider_meta.get("cached") else 1,
            )
        evidence = decoded.get("visual_evidence", [])
        if not isinstance(evidence, list):
            evidence = []
        evidence = [
            str(item).strip()[:120]
            for item in evidence
            if isinstance(item, (str, int, float)) and str(item).strip()
        ][:4]
        if confidence < 0.90 or len(evidence) < 2:
            return _generic_detection(
                "Visual game classification did not meet the confidence and evidence requirements; generic analysis was selected.",
                method="visual",
                visual_confidence=round(confidence, 3),
                visual_evidence=evidence,
                vision_provider="openrouter" if vision_request is not None else "local_ollama",
                vision_model=provider_meta.get("model") if provider_meta else model,
                vision_usage=provider_meta.get("usage", {}) if provider_meta else {},
                vision_cache_hit=bool(provider_meta.get("cached")) if provider_meta else False,
                vision_request_count=0 if provider_meta.get("cached") else 1,
            )
        return {
            "method": "visual",
            "resolved_profile": profile_id,
            "confidence": round(confidence, 3),
            "matched_signatures": [],
            "visual_evidence": evidence,
            "vision_provider": "openrouter" if vision_request is not None else "local_ollama",
            "vision_model": provider_meta.get("model") if provider_meta else model,
            "vision_usage": provider_meta.get("usage", {}) if provider_meta else {},
            "vision_cache_hit": bool(provider_meta.get("cached")) if provider_meta else False,
            "vision_request_count": 0 if provider_meta.get("cached") else 1,
            "reason": "The selected vision model identified the supported game from multiple visible HUD and gameplay cues.",
        }
    except Exception as exc:
        detail = str(exc).strip()[:200] or type(exc).__name__
        logger.warning("Visual game detection failed: %s: %s", type(exc).__name__, detail)
        return _generic_detection(
            f"Visual game detection failed ({type(exc).__name__}: {detail}); generic analysis was selected.",
            method="visual_unavailable",
            vision_provider="openrouter" if vision_request is not None else "local_ollama",
            vision_model=None if vision_request is not None else model,
            vision_cache_hit=False,
            vision_request_count=1 if vision_request is not None else 0,
        )


def resolve_game_profile(
    requested_profile: str | None,
    ocr_samples: list[dict[str, Any]],
    *,
    frames: list[Path] | None = None,
    vision_request: Callable[[str, str, list[str]], dict[str, Any]] | None = None,
) -> tuple[GameProfile, dict[str, Any]]:
    requested = str(requested_profile or "auto").strip().lower()
    if resolve_profile_id(requested) == "auto":
        detection = detect_game_profile(ocr_samples)
        if detection["resolved_profile"] == "generic" and frames:
            visual_detection = detect_game_profile_from_frames(frames, vision_request=vision_request)
            if visual_detection["resolved_profile"] != "generic":
                detection = visual_detection
            else:
                detection = {
                    **detection,
                    "visual_fallback": visual_detection,
                    "reason": visual_detection.get("reason", detection["reason"]),
                }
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
