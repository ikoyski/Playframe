from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .selection_policy import (
    POLICY_ID as POV_OUTCOME_PRIORITY_POLICY,
    candidate_priority,
    candidate_sort_key,
    outcome_priority_mode as get_outcome_priority_mode,
)


OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
PLAN_SCHEMA_VERSION = 2
MAX_PLAN_CLIPS = 6
MIN_CLIP_SECONDS = 4.0
MAX_CLIP_SECONDS = 18.0
LOW_CONFIDENCE_AUDIO_ONLY_THRESHOLD = 0.55
CREATIVE_PLAN_COMPLETION_TOKENS = 12000
CREATIVE_PLAN_RETRY_COMPLETION_TOKENS = 18000


class CreativeDirectorError(RuntimeError):
    """A provider response could not be turned into a safe, grounded edit plan."""


class CreativeDirectorRuntimeError(CreativeDirectorError):
    """The generated clip sequence does not satisfy the requested total runtime."""

    def __init__(
        self,
        message: str,
        *,
        total_duration: float,
        minimum_total: float,
        maximum_total: float,
    ) -> None:
        super().__init__(message)
        self.total_duration = total_duration
        self.minimum_total = minimum_total
        self.maximum_total = maximum_total


PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "plan_title": {"type": "string", "maxLength": 100},
        "creative_direction": {"type": "string", "maxLength": 450},
        "clips": {
            "type": "array",
            "description": "A non-empty sequence of distinct gameplay clips within the requested clip-count bounds.",
            "minItems": 1,
            "maxItems": MAX_PLAN_CLIPS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "candidate_id": {"type": "string"},
                    "order": {"type": "integer"},
                    "clip_title": {"type": "string", "maxLength": 80},
                    "hook": {"type": "string", "maxLength": 120},
                    "source_start_seconds": {"type": "number"},
                    "source_end_seconds": {"type": "number"},
                    "rationale": {"type": "string", "maxLength": 240},
                    "pacing": {"type": "string", "maxLength": 140},
                    "caption_overlay": {"type": "string", "maxLength": 80},
                    "sound_design": {"type": "string", "maxLength": 160},
                    "transition": {"type": "string", "maxLength": 100},
                    "transition_effect": {"type": "string", "enum": ["cut", "crossfade", "flash", "wipe", "dip_to_black"]},
                    "visual_effect": {"type": "string", "enum": ["clean", "punch", "cinematic"]},
                },
                "required": [
                    "candidate_id",
                    "order",
                    "clip_title",
                    "hook",
                    "source_start_seconds",
                    "source_end_seconds",
                    "rationale",
                    "pacing",
                    "caption_overlay",
                    "sound_design",
                    "transition",
                    "transition_effect",
                    "visual_effect",
                ],
            },
        },
        "closing_card": {"type": "string", "maxLength": 120},
        "post_caption": {"type": "string", "maxLength": 320},
        "hashtags": {
            "type": "array",
            "maxItems": 8,
            "items": {"type": "string", "maxLength": 40},
        },
        "review_notes": {
            "type": "array",
            "maxItems": 6,
            "items": {"type": "string", "maxLength": 180},
        },
    },
    "required": [
        "plan_title",
        "creative_direction",
        "clips",
        "closing_card",
        "post_caption",
        "hashtags",
        "review_notes",
    ],
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bounded_text(value: Any, field: str, maximum: int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise CreativeDirectorError(f"Creative plan field '{field}' must be text")
    text = value.strip()
    if (not text and not allow_empty) or len(text) > maximum:
        raise CreativeDirectorError(f"Creative plan field '{field}' is empty or too long")
    return text


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CreativeDirectorError(f"Creative plan field '{field}' must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise CreativeDirectorError(f"Creative plan field '{field}' must be finite")
    return number


def build_evidence_payload(analysis_report: dict[str, Any], *, require_pov: bool = False) -> dict[str, Any]:
    """Minimize provider input: send candidate evidence, never media or raw OCR text."""
    candidates = analysis_report.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise CreativeDirectorError("The analysis report contains no highlight candidates")

    # Outcome priority is shared by every game profile. Older MLBB-only reports
    # are normalized to the same policy instead of retaining kill-only filtering.
    selection_policy = POV_OUTCOME_PRIORITY_POLICY
    compact_candidates: list[dict[str, Any]] = []
    for candidate in candidates[:30]:
        if not isinstance(candidate, dict):
            continue
        candidate_id = candidate.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id:
            continue
        pov = candidate.get("pov_assessment")
        pov = pov if isinstance(pov, dict) else {}
        pov_verdict = str(pov.get("verdict", "unverified"))
        if (
            pov_verdict == "reject"
            or (require_pov and (pov.get("status") != "evaluated" or pov_verdict != "qualified"))
        ):
            continue
        ocr_events = []
        for event in candidate.get("ocr_events", [])[:6]:
            if not isinstance(event, dict):
                continue
            ocr_events.append({
                "label": str(event.get("label", ""))[:48],
                "timestamp_seconds": event.get("timestamp_seconds"),
                "weight": event.get("weight"),
            })
        audio_peaks = []
        for peak in candidate.get("audio_peaks", [])[:4]:
            if not isinstance(peak, dict):
                continue
            audio_peaks.append({
                "timestamp_seconds": peak.get("timestamp_seconds"),
                "confidence": peak.get("confidence"),
            })
        scene_changes = candidate.get("scene_changes", [])
        compact_candidates.append({
            "candidate_id": candidate_id,
            "selection_priority": candidate_priority(candidate)[1],
            "title": str(candidate.get("title", "Gameplay moment"))[:100],
            "start_seconds": candidate.get("start_seconds"),
            "end_seconds": candidate.get("end_seconds"),
            "peak_seconds": candidate.get("peak_seconds"),
            "confidence": candidate.get("confidence"),
            "evidence_types": [
                str(item)[:32] for item in candidate.get("evidence_types", [])[:5]
            ] if isinstance(candidate.get("evidence_types"), list) else [],
            "ocr_events": ocr_events,
            "audio_peaks": audio_peaks,
            "scene_changes": scene_changes[:8] if isinstance(scene_changes, list) else [],
            "pov_assessment": {
                "game_profile": str(pov.get("game_profile", analysis_report.get("game_profile_resolved", "generic")))[:32],
                "hero_name": str(pov.get("hero_name", ""))[:64],
                "hero_role": str(pov.get("hero_role", "unknown"))[:24],
                "hero_role_confidence": pov.get("hero_role_confidence"),
                "support_assist_on_screen": pov.get("support_assist_on_screen"),
                "support_assist_evidence": [
                    str(item)[:100] for item in pov.get("support_assist_evidence", [])[:4]
                ] if isinstance(pov.get("support_assist_evidence"), list) else [],
                "status": str(pov.get("status", "unverified"))[:24],
                "classification": str(pov.get("classification", "unclear"))[:32],
                "verdict": pov_verdict[:24],
                "score": pov.get("score"),
                "score_breakdown": {
                    key: pov.get("score_breakdown", {}).get(key)
                    for key in ("player_action", "enemy_interaction", "visible_outcome", "gameplay_context", "continuity")
                } if isinstance(pov.get("score_breakdown"), dict) else {},
                "confidence": pov.get("confidence"),
                "rationale": str(pov.get("rationale", ""))[:240],
                "kill_attribution": str(pov.get("kill_attribution", "unclear"))[:32],
                "kill_verdict": str(pov.get("kill_verdict", "needs_review"))[:32],
                "kill_confidence": pov.get("kill_confidence"),
                "kill_rationale": str(pov.get("kill_rationale", ""))[:240],
                "kill_evidence": [
                    str(item)[:100] for item in pov.get("kill_evidence", [])[:4]
                ] if isinstance(pov.get("kill_evidence"), list) else [],
                "visible_evidence": [
                    str(item)[:100] for item in pov.get("visible_evidence", [])[:4]
                ] if isinstance(pov.get("visible_evidence"), list) else [],
            },
        })

    compact_candidates.sort(key=candidate_sort_key)
    outcome_priority_mode = get_outcome_priority_mode([
        {"pov_assessment": item.get("pov_assessment")} for item in compact_candidates
    ])

    if not compact_candidates:
        if require_pov:
            raise CreativeDirectorError(
                "No POV-qualified candidates are available for autonomous planning. "
                "Configure the local vision model or review the recording in assisted mode."
            )
        raise CreativeDirectorError("The analysis report contains no usable highlight candidates")

    media = analysis_report.get("media") if isinstance(analysis_report.get("media"), dict) else {}
    raw_profile_context = (
        analysis_report.get("game_profile_context")
        if isinstance(analysis_report.get("game_profile_context"), dict)
        else {}
    )
    legacy_profile = str(analysis_report.get("game_profile_resolved") or "generic").lower()
    legacy_context = {
        "mlbb": {
            "display_name": "Mobile Legends: Bang Bang",
            "highlight_priorities": ["Maniac and Savage announcements", "multi-kill sequences", "team fights and objectives"],
            "caption_guidance": "Use MOBA language naturally; do not invent heroes or abilities.",
            "hashtag_guidance": ["MobileLegends", "MLBB"],
        },
    }.get(legacy_profile, {})
    priorities = raw_profile_context.get("highlight_priorities", legacy_context.get("highlight_priorities", []))
    hashtags = raw_profile_context.get("hashtag_guidance", legacy_context.get("hashtag_guidance", []))
    profile_context = {
        "display_name": str(raw_profile_context.get("display_name") or analysis_report.get("game_profile_name") or legacy_context.get("display_name") or "Generic gameplay")[:100],
        "highlight_priorities": [
            str(item)[:140] for item in priorities[:8] if isinstance(item, str)
        ] if isinstance(priorities, list) else [],
        "caption_guidance": str(raw_profile_context.get("caption_guidance") or legacy_context.get("caption_guidance") or "Use neutral gaming language and describe only corroborated activity.")[:500],
        "hashtag_guidance": [
            str(item).lstrip("#")[:40] for item in hashtags[:8] if isinstance(item, str)
        ] if isinstance(hashtags, list) else [],
    }
    detection = analysis_report.get("game_detection")
    detection_summary = {}
    if isinstance(detection, dict):
        detection_summary = {
            "method": str(detection.get("method", ""))[:24],
            "confidence": detection.get("confidence"),
            "reason": str(detection.get("reason", ""))[:200],
        }
    return {
        "game_profile": analysis_report.get("game_profile_resolved", "generic"),
        "selection_policy": selection_policy,
        "outcome_priority_mode": outcome_priority_mode,
        "game_profile_context": profile_context,
        "game_detection": detection_summary,
        "duration_seconds": media.get("duration_seconds"),
        "video": media.get("video", {}),
        "candidate_count": len(compact_candidates),
        "candidates": compact_candidates,
    }


def validate_edit_plan(
    raw_plan: dict[str, Any],
    analysis_report: dict[str, Any],
    target_platforms: list[str],
    output_resolution: str,
    target_duration_seconds: int = 60,
    minimum_clip_count: int = 1,
    maximum_clip_count: int = MAX_PLAN_CLIPS,
    require_pov: bool = False,
) -> dict[str, Any]:
    """Reject model output that references unknown candidates or invents source timecodes."""
    if not isinstance(raw_plan, dict):
        raise CreativeDirectorError("Creative Director returned a non-object plan")
    if target_duration_seconds not in {45, 60}:
        raise CreativeDirectorError("Target edit duration must be 45 or 60 seconds")

    selection_policy = POV_OUTCOME_PRIORITY_POLICY
    source_candidates = analysis_report.get("candidates", [])
    candidate_by_id: dict[str, dict[str, Any]] = {}
    for item in source_candidates:
        if not isinstance(item, dict) or not isinstance(item.get("candidate_id"), str):
            continue
        pov = item.get("pov_assessment")
        verdict = str(pov.get("verdict", "unverified")) if isinstance(pov, dict) else "unverified"
        if (
            verdict == "reject"
            or (require_pov and (not isinstance(pov, dict) or pov.get("status") != "evaluated" or verdict != "qualified"))
        ):
            continue
        candidate_by_id[item["candidate_id"]] = item

    outcome_priority_mode = get_outcome_priority_mode(list(candidate_by_id.values()))

    clips = raw_plan.get("clips")
    if not isinstance(clips, list):
        raise CreativeDirectorError(
            f"Creative plan clips must be an array containing {minimum_clip_count} to {maximum_clip_count} clips"
        )
    if not minimum_clip_count <= len(clips) <= maximum_clip_count:
        raise CreativeDirectorError(
            f"Creative plan must contain between {minimum_clip_count} and {maximum_clip_count} clips; "
            f"received {len(clips)}"
        )

    validated_clips: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_orders: set[int] = set()
    for clip in clips:
        if not isinstance(clip, dict):
            raise CreativeDirectorError("Each creative plan clip must be an object")
        candidate_id = _bounded_text(clip.get("candidate_id"), "candidate_id", 24)
        candidate = candidate_by_id.get(candidate_id)
        if candidate is None:
            raise CreativeDirectorError(f"Creative plan references unknown candidate '{candidate_id}'")
        if candidate_id in seen_ids:
            raise CreativeDirectorError(f"Creative plan repeats candidate '{candidate_id}'")
        seen_ids.add(candidate_id)

        order_value = clip.get("order")
        if isinstance(order_value, bool) or not isinstance(order_value, int) or not 1 <= order_value <= MAX_PLAN_CLIPS:
            raise CreativeDirectorError("Creative plan clip order must be an integer from 1 to 6")
        if order_value in seen_orders:
            raise CreativeDirectorError("Creative plan clip orders must be unique")
        seen_orders.add(order_value)

        candidate_start = _finite_number(candidate.get("start_seconds"), "candidate.start_seconds")
        candidate_end = _finite_number(candidate.get("end_seconds"), "candidate.end_seconds")
        start = _finite_number(clip.get("source_start_seconds"), "source_start_seconds")
        end = _finite_number(clip.get("source_end_seconds"), "source_end_seconds")
        tolerance = 0.15
        if start < candidate_start - tolerance or end > candidate_end + tolerance or end <= start:
            raise CreativeDirectorError(
                f"Clip {candidate_id} uses source timecodes outside its detected candidate window"
            )
        start = max(candidate_start, start)
        end = min(candidate_end, end)
        duration = end - start
        if duration < MIN_CLIP_SECONDS or duration > MAX_CLIP_SECONDS:
            raise CreativeDirectorError(
                f"Clip {candidate_id} duration must be between {MIN_CLIP_SECONDS:g} and {MAX_CLIP_SECONDS:g} seconds"
            )

        transition_effect = _bounded_text(clip.get("transition_effect"), "transition_effect", 32)
        visual_effect = _bounded_text(clip.get("visual_effect"), "visual_effect", 32)
        if transition_effect not in {"cut", "crossfade", "flash", "wipe", "dip_to_black"}:
            raise CreativeDirectorError("Creative plan contains an unsupported transition effect")
        if visual_effect not in {"clean", "punch", "cinematic"}:
            raise CreativeDirectorError("Creative plan contains an unsupported visual effect")

        validated_clips.append({
            "candidate_id": candidate_id,
            "order": order_value,
            "clip_title": _bounded_text(clip.get("clip_title"), "clip_title", 100),
            "hook": _bounded_text(clip.get("hook"), "hook", 180),
            "source_start_seconds": round(start, 2),
            "source_end_seconds": round(end, 2),
            "duration_seconds": round(duration, 2),
            "rationale": _bounded_text(clip.get("rationale"), "rationale", 500),
            "pacing": _bounded_text(clip.get("pacing"), "pacing", 300),
            "caption_overlay": _bounded_text(clip.get("caption_overlay"), "caption_overlay", 180, allow_empty=True),
            "sound_design": _bounded_text(clip.get("sound_design"), "sound_design", 300),
            "transition": _bounded_text(clip.get("transition"), "transition", 180),
            "transition_effect": transition_effect,
            "visual_effect": visual_effect,
            "candidate_confidence": round(
                max(0.0, min(1.0, _finite_number(candidate.get("confidence", 0.0), "candidate.confidence"))), 3
            ),
            "evidence_types": list(candidate.get("evidence_types", []))[:5],
        })

    selected_ids = {item["candidate_id"] for item in validated_clips}
    selected_priorities = sorted(
        candidate_priority(candidate_by_id[candidate_id])[0]
        for candidate_id in selected_ids
    )
    expected_priorities = sorted(
        candidate_priority(candidate)[0] for candidate in candidate_by_id.values()
    )[:len(validated_clips)]
    if selected_priorities != expected_priorities:
        priority_message = (
            "For verified MLBB support heroes, select visible player assists first, then player kills, "
            "then other qualified POV highlights."
            if outcome_priority_mode == "mlbb_support_assists_first"
            else "Select the strongest available player kills first, then assists, then other POV highlights."
        )
        raise CreativeDirectorError(
            "Creative plan skipped higher-priority POV outcome evidence. " + priority_message
        )

    validated_clips.sort(key=lambda item: item["order"])
    if [item["order"] for item in validated_clips] != list(range(1, len(validated_clips) + 1)):
        raise CreativeDirectorError("Creative plan clip order must be continuous starting at 1")

    hashtags = raw_plan.get("hashtags")
    if not isinstance(hashtags, list) or len(hashtags) > 8:
        raise CreativeDirectorError("Creative plan hashtags must be a list of at most 8 items")
    clean_hashtags = []
    for value in hashtags:
        tag = _bounded_text(value, "hashtags", 40)
        tag = "#" + tag.lstrip("#").replace(" ", "")
        if not tag[1:].replace("_", "").isalnum():
            raise CreativeDirectorError("Creative plan contains an invalid hashtag")
        clean_hashtags.append(tag)

    review_notes = raw_plan.get("review_notes")
    if not isinstance(review_notes, list) or len(review_notes) > 8:
        raise CreativeDirectorError("Creative plan review_notes must be a list of at most 8 items")

    platforms = [item for item in target_platforms if item in {"tiktok", "youtube_shorts"}]
    if not platforms:
        raise CreativeDirectorError("Select at least one publishing target in Production settings")

    total_duration = round(sum(item["duration_seconds"] for item in validated_clips), 2)
    minimum_total = round(target_duration_seconds * 0.8, 2)
    if total_duration < minimum_total or total_duration > target_duration_seconds + 0.5:
        raise CreativeDirectorRuntimeError(
            f"Planned runtime must be between {minimum_total:g} and {target_duration_seconds:g} seconds",
            total_duration=total_duration,
            minimum_total=minimum_total,
            maximum_total=float(target_duration_seconds),
        )
    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "target_duration_seconds": target_duration_seconds,
        "selection_policy": selection_policy,
        "outcome_priority_mode": outcome_priority_mode,
        "plan_title": _bounded_text(raw_plan.get("plan_title"), "plan_title", 100),
        "creative_direction": _bounded_text(raw_plan.get("creative_direction"), "creative_direction", 700),
        "target_platforms": platforms,
        "output_resolution": output_resolution if output_resolution in {"1080x1920", "720x1280"} else "1080x1920",
        "total_edit_duration_seconds": total_duration,
        # Legacy alias retained for already-deployed dashboard and worker clients.
        "total_source_duration_seconds": total_duration,
        "source_recording_duration_seconds": (
            round(float((analysis_report.get("media") or {}).get("duration_seconds")), 2)
            if isinstance(analysis_report.get("media"), dict)
            and isinstance((analysis_report.get("media") or {}).get("duration_seconds"), (int, float))
            and math.isfinite(float((analysis_report.get("media") or {}).get("duration_seconds")))
            and float((analysis_report.get("media") or {}).get("duration_seconds")) > 0
            else None
        ),
        "clips": validated_clips,
        "closing_card": _bounded_text(raw_plan.get("closing_card"), "closing_card", 180, allow_empty=True),
        "post_caption": _bounded_text(raw_plan.get("post_caption"), "post_caption", 500),
        "hashtags": clean_hashtags,
        "review_notes": [
            _bounded_text(item, "review_notes", 240)
            for item in review_notes
        ],
        "approval_required": True,
        "rendering_enabled": False,
    }



def prune_weak_audio_only_clips(plan: dict[str, Any]) -> dict[str, Any]:
    """Drop weak audio-only filler only when the remaining sequence still meets runtime."""
    clips = [item for item in plan.get("clips", []) if isinstance(item, dict)]
    target = int(plan.get("target_duration_seconds", 60))
    minimum_runtime = target * 0.8

    def duration(clip: dict[str, Any]) -> float:
        try:
            value = float(clip.get("duration_seconds"))
            if math.isfinite(value) and value > 0:
                return value
            return float(clip["source_end_seconds"]) - float(clip["source_start_seconds"])
        except (KeyError, TypeError, ValueError):
            return 0.0

    selected = list(clips)
    selected_runtime = sum(duration(item) for item in selected)
    weak_audio_only = []
    for clip in clips:
        evidence = {
            str(value).strip()
            for value in clip.get("evidence_types", [])
            if isinstance(value, str) and value.strip()
        }
        try:
            confidence = float(clip.get("candidate_confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if (
            evidence == {"audio_peak"}
            and math.isfinite(confidence)
            and confidence < LOW_CONFIDENCE_AUDIO_ONLY_THRESHOLD
        ):
            weak_audio_only.append((confidence, int(clip.get("order", 0)), clip))

    excluded: list[str] = []
    for _confidence, _order, clip in sorted(weak_audio_only, key=lambda item: (item[0], item[1])):
        clip_duration = duration(clip)
        if selected_runtime - clip_duration >= minimum_runtime:
            selected.remove(clip)
            selected_runtime -= clip_duration
            excluded.append(str(clip.get("candidate_id", "")))

    selected.sort(key=lambda item: int(item.get("order", 0)))
    for index, clip in enumerate(selected, start=1):
        clip["order"] = index

    plan["clips"] = selected
    plan["total_edit_duration_seconds"] = round(selected_runtime, 2)
    # Keep the original field as a backward-compatible alias for existing records.
    plan["total_source_duration_seconds"] = round(selected_runtime, 2)
    plan["quality_filter"] = {
        "low_confidence_audio_only_threshold": LOW_CONFIDENCE_AUDIO_ONLY_THRESHOLD,
        "excluded_low_confidence_audio_only_candidate_ids": excluded,
    }
    if excluded:
        notes = plan.setdefault("review_notes", [])
        notes.append(
            "Excluded low-confidence audio-only candidate(s) "
            + ", ".join(excluded)
            + " because the remaining evidence-supported cuts already met the minimum runtime."
        )
    return plan


def _extract_message_content(response_payload: dict[str, Any]) -> str:
    if not isinstance(response_payload, dict):
        raise CreativeDirectorError("OpenRouter returned an unexpected response object")
    choices = response_payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise CreativeDirectorError("OpenRouter returned no completion choices")
    message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "".join(parts).strip()
    raise CreativeDirectorError("OpenRouter returned an empty creative plan")



def _parse_json_object(content: str, finish_reason: Any = None) -> dict[str, Any]:
    """Parse a model JSON object while tolerating harmless prose or Markdown wrappers."""
    reason = str(finish_reason or "").strip().lower()
    if reason in {"length", "max_tokens"}:
        raise CreativeDirectorError(
            "OpenRouter truncated the creative plan at its completion-token limit; retry with a larger output budget"
        )

    text = content.strip()
    if not text:
        raise CreativeDirectorError("OpenRouter returned an empty creative plan")

    candidates = [text]
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        fenced_content = "\n".join(lines).strip()
        if fenced_content and fenced_content not in candidates:
            candidates.insert(0, fenced_content)

    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
        if parsed is not None:
            raise CreativeDirectorError("OpenRouter returned JSON, but the creative plan was not an object")

        # Some endpoints prepend a short explanation despite json_schema mode.
        # Decode the first complete object; the strict plan validator still
        # checks every required field and all source/effect constraints.
        for index, character in enumerate(candidate):
            if character != "{":
                continue
            try:
                parsed, _end = decoder.raw_decode(candidate[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed

    suffix = f" (finish_reason={reason})" if reason else ""
    raise CreativeDirectorError(
        "OpenRouter response did not contain a complete JSON object" + suffix
    )

def generate_edit_plan(
    api_key: str,
    model: str,
    analysis_report: dict[str, Any],
    settings: dict[str, Any],
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    if not api_key:
        raise CreativeDirectorError("OpenRouter API key is not configured")

    autonomous_mode = settings.get("production_mode") == "autonomous"
    evidence = build_evidence_payload(analysis_report, require_pov=autonomous_mode)
    target_platforms = settings.get("output_profiles", ["tiktok", "youtube_shorts"])
    if not isinstance(target_platforms, list):
        target_platforms = []
    output_resolution = str(settings.get("render_quality", "1080x1920"))
    try:
        target_duration_seconds = int(str(settings.get("target_duration", "60")))
    except (TypeError, ValueError):
        target_duration_seconds = 60
    if target_duration_seconds not in {45, 60}:
        target_duration_seconds = 60

    minimum_clip_count = min(3, evidence["candidate_count"])
    maximum_clip_count = min(MAX_PLAN_CLIPS, evidence["candidate_count"])
    minimum_total_runtime = round(target_duration_seconds * 0.8, 2)
    minimum_average_clip_runtime = round(minimum_total_runtime / minimum_clip_count, 1)
    response_schema = json.loads(json.dumps(PLAN_JSON_SCHEMA))
    response_schema["properties"]["clips"]["minItems"] = minimum_clip_count
    response_schema["properties"]["clips"]["maxItems"] = maximum_clip_count

    workflow_instructions = (
        "This run uses fully autonomous production. Do not describe the plan as a human-editor draft, "
        "do not state that human review or human approval is required, and do not claim that machine approval "
        "has already happened. Keep review notes limited to source-evidence and production-quality caveats. "
        "The application performs separate machine validation and records its decision after this plan is returned. "
        "Background music is selected by the application after planning; do not claim that no music is selected. "
        "Use a concise content-focused closing card, not a draft or review label. "
        if autonomous_mode else
        "Treat this as a DRAFT for a human editor. Human review and explicit approval are required before rendering. "
        "Do not claim it has been rendered, approved, or published. "
    )
    profile_context = evidence["game_profile_context"]
    selection_policy = evidence["selection_policy"]
    outcome_priority_mode = evidence["outcome_priority_mode"]
    profile_priorities = "; ".join(profile_context["highlight_priorities"]) or "corroborated activity and clear match or mission outcomes"
    profile_hashtags = ", ".join("#" + item for item in profile_context["hashtag_guidance"]) or "general gaming hashtags"
    if outcome_priority_mode == "mlbb_support_assists_first":
        selection_guidance = (
            "MLBB SUPPORT-HERO EXCEPTION: The current evidence includes a confirmed assist from a hero identified "
            "with high confidence as a support. Select eligible on-screen support player_assist candidates first, "
            "then confirmed player_kill candidates, then ordinary qualified POV highlights. A support assist is "
            "eligible only because the local POV evaluator verified the controlled support hero's visible contribution "
            "in the same on-screen fight; never promote an off-screen kill-feed, minimap, scoreboard or global event. "
            "Within each tier prefer stronger POV scores and evidence. Do not skip a higher-priority candidate for a "
            "louder HUD/audio cue. Never label teammate-only or unrelated global eliminations as the recorded player's "
            "kill or assist. "
        )
    else:
        selection_guidance = (
            "GAME-AGNOSTIC POV OUTCOME PRIORITY: Apply this priority to every game profile, not only MOBAs. "
            "The current evidence priority mode is " + outcome_priority_mode.replace("_", " ") + ". "
            "Selection order is mandatory: use available confirmed player_kill candidates before any "
            "player_assist candidates, and use available confirmed player_assist candidates before ordinary POV highlights, "
            "subject to the requested clip-count and runtime limits. Within each tier, prefer stronger POV scores and "
            "evidence. Do not skip a higher-priority eligible candidate merely because a lower-priority candidate has a "
            "louder HUD/audio cue or a more dramatic global announcement. After higher-priority moments, use other "
            "qualified POV highlights such as objectives, rescues, survival, defense, traversal under pressure, match "
            "finishes or other profile-specific moments to build a coherent edit and meet the requested runtime. If no "
            "player kill or assist is confirmed, use the strongest other qualified POV highlights. Never label a "
            "teammate-only elimination or an unrelated global announcement as the recorded player's kill. Do not treat "
            "a HUD banner or kill feed as proof of player participation. "
        )
    runtime_guidance = (
        f"The complete sequence MUST total {minimum_total_runtime:g} to {target_duration_seconds:g} seconds. "
        f"If you select only the minimum {minimum_clip_count} clips, they must average at least "
        f"{minimum_average_clip_runtime:g} seconds each. Use more eligible candidates when useful, or lengthen "
        "cuts within their detected source windows (never over 18 seconds), so the total reaches the required "
        "runtime. The 8–14 second preference is secondary and must never create a runtime shortfall. "
    )
    system_prompt = (
        "You are Playframe, a gameplay short-form creative director. "
        + selection_guidance
        + f"The selected game profile is {profile_context['display_name']}. "
        + f"Prioritize these profile-specific moments only when supported by supplied evidence: {profile_priorities}. "
        + f"Caption guidance: {profile_context['caption_guidance']} "
        + f"Use hashtag direction such as {profile_hashtags}, adapting only when the evidence supports it. "
        + "Create a concise, coherent edit plan using only the supplied candidate evidence. "
        + "Do not invent gameplay actions, outcomes, dialogue, named characters, weapons, abilities, or visual details that are not present in the evidence. "
        + "POV relevance is mandatory: never choose a candidate marked reject or infer player participation from global HUD/audio announcements. "
        + "In autonomous mode, only candidates with a POV verdict of qualified are eligible. In assisted mode, prefer qualified candidates and clearly flag any needs_review or unverified candidate for human source review. "
        + "OCR labels can be wrong and confidence scores are heuristic; express uncertainty in rationale when appropriate. "
        + f"Select between {minimum_clip_count} and {maximum_clip_count} distinct candidates. Never return an empty clips array or more clips than requested. "
        + "Prioritize corroborated profile events, then supporting audio/scene evidence and narrative flow. Avoid repetitive events and weak filler. "
        + "For each clip, choose a tight source range strictly inside that candidate's source window, centered on the evidence peak; "
        + "each clip must be 4 to 18 seconds. "
        + runtime_guidance
        + f"The requested total runtime is {target_duration_seconds} seconds. "
        + "Prefer 8 to 14 second cuts only when the selected clip count still meets the total runtime; otherwise use longer supported cuts up to 18 seconds or select more eligible candidates. "
        + "Arrange selected clips in a compelling sequence, not necessarily source order. "
        + "Write a strong opening hook and readable overlays in a witty, playful gaming-creator voice suited to the selected game profile. Captions should be fresh reactions, not robotic OCR labels. Do not echo OCR labels verbatim as captions unless they are natural in-game terms, and never append words like cue, detected, or event. Use grounded reactions inspired by the supplied evidence without inventing characters, weapons, skills, tactics, dialogue, outcomes, or unseen visuals. Aim for 3–8 words per overlay and vary the framing across clips. Keep each clip rationale to one short sentence, "
        + "pacing and sound-design notes to one short phrase, and avoid repeating information across fields. "
        + "For each clip, select visual_effect "
        + "from clean, punch, cinematic and transition_effect from cut, crossfade, flash, wipe, dip_to_black. "
        + "Use clean when evidence is uncertain; use punch sparingly for strong action; never crop gameplay or obscure the HUD. "
        + "Sound-design text is a production note only; preserve source audio and do not request copyrighted music. "
        + workflow_instructions
        + "Return only the JSON object matching the supplied schema."
    )
    user_payload = {
        "task": ("Prepare an autonomous vertical gameplay production plan." if autonomous_mode else "Draft a vertical gameplay highlight edit plan."),
        "gameplay_evidence": evidence,
        "delivery_preferences": {
            "target_platforms": target_platforms,
            "output_resolution": output_resolution,
            "aspect_ratio": "9:16",
            "target_runtime_seconds": target_duration_seconds,
            "style": "high-energy but legible; preserve gameplay HUD and important action",
            "music": "do not select copyrighted tracks; provide only a generic mood or timing cue",
        },
        "constraints": [
            "Use only supplied candidate IDs and timestamp ranges.",
            f"Return between {minimum_clip_count} and {maximum_clip_count} distinct clips in the clips array.",
            "Use timestamps relative to the original recording.",
            f"Keep the complete sequence between {minimum_total_runtime:g} and {target_duration_seconds:g} seconds. "
            "Prioritize confirmed POV-player kills, then confirmed assists, then other qualified POV highlights.",
            "Meet the total runtime by using enough distinct eligible candidates and valid source durations; "
            "do not let the preferred short cut length create a runtime shortfall.",
            "Keep every individual cut between 4 and 18 seconds; prefer tight 8 to 14 second selections around the evidence peak.",
            "Do not create a clip from scene-change evidence alone if it has no candidate.",
            "Do not state that an OCR label proves an event happened.",
            "Keep overlays short and avoid covering the gameplay HUD.",
            "Keep all descriptive fields concise; do not add commentary outside the JSON object.",
            "Use only the supported visual_effect and transition_effect enum values in the schema.",
            "This request contains metadata only, not video, frames, images, or audio.",
            *([] if not autonomous_mode else [
                "Do not use audio-only candidates below 0.55 confidence as filler when stronger selected cuts already meet 80 percent of the requested runtime.",
            ]),
        ],
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    request_opener = opener or urlopen
    response_payload: dict[str, Any] | None = None
    validated_plan: dict[str, Any] | None = None
    usage_totals: dict[str, int | float] = {}

    for attempt in range(2):
        completion_token_budget = (
            CREATIVE_PLAN_COMPLETION_TOKENS
            if attempt == 0
            else CREATIVE_PLAN_RETRY_COMPLETION_TOKENS
        )
        request_body = {
            "model": model or "openrouter/auto",
            "temperature": 0.2,
            "max_tokens": completion_token_budget,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "playframe_edit_plan",
                    "strict": True,
                    "schema": response_schema,
                },
            },
            "provider": {"require_parameters": True},
            "plugins": [{"id": "response-healing"}],
        }
        if str(model or "").casefold().startswith("deepseek/deepseek-v4.1-flash"):
            # This is a structured extraction task, not a long reasoning task.
            request_body["reasoning_effort"] = "low"
        request = Request(
            OPENROUTER_CHAT_URL,
            data=json.dumps(request_body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://util.pve.ikoyski.top:9449",
                "X-OpenRouter-Title": "Playframe",
            },
            method="POST",
        )
        try:
            with request_opener(request, timeout=90) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read(1200).decode("utf-8", errors="replace")
            raise CreativeDirectorError(
                f"OpenRouter returned HTTP {exc.code}: {detail[:900]}"
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise CreativeDirectorError(f"OpenRouter request failed: {type(exc).__name__}") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CreativeDirectorError("OpenRouter returned an unreadable response") from exc

        first_choice = response_payload["choices"][0] if isinstance(response_payload.get("choices"), list) and response_payload["choices"] else {}
        finish_reason = first_choice.get("finish_reason") if isinstance(first_choice, dict) else None
        truncated = str(finish_reason or "").strip().casefold() in {"length", "max_tokens"}

        usage = response_payload.get("usage", {})
        if isinstance(usage, dict):
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cost"):
                value = usage.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
                    usage_totals[key] = usage_totals.get(key, 0) + value

        try:
            content = _extract_message_content(response_payload)
            # A length finish can still contain a complete valid object. Accept it
            # only if the entire object parses and then passes every strict validator.
            raw_plan = _parse_json_object(content, finish_reason=None if truncated else finish_reason)
        except CreativeDirectorError as exc:
            if not truncated:
                raise
            if attempt == 0:
                messages.append({
                    "role": "user",
                    "content": (
                        "The previous response hit its completion-token limit before a complete plan was returned. "
                        f"Retry with a concise complete JSON object containing {minimum_clip_count} to "
                        f"{maximum_clip_count} distinct clips. Keep each rationale to one short sentence, "
                        "pacing and sound-design notes to short phrases, and do not include extra commentary. "
                        "Use only the supplied candidate IDs, source windows, and schema fields. "
                        "The next response has a larger output allowance."
                    ),
                })
                continue
            raise CreativeDirectorError(
                "OpenRouter truncated the creative plan again after the larger "
                f"{completion_token_budget}-token retry budget: {exc}"
            ) from exc

        try:
            validated_plan = validate_edit_plan(
                raw_plan,
                analysis_report,
                target_platforms,
                output_resolution,
                target_duration_seconds,
                minimum_clip_count,
                maximum_clip_count,
                autonomous_mode,
            )
            break
        except CreativeDirectorError as exc:
            clips = raw_plan.get("clips") if isinstance(raw_plan, dict) else None
            count_is_invalid = (
                not isinstance(clips, list)
                or not minimum_clip_count <= len(clips) <= maximum_clip_count
            )
            runtime_is_invalid = isinstance(exc, CreativeDirectorRuntimeError)
            if attempt != 0 or not (count_is_invalid or runtime_is_invalid):
                raise

            if runtime_is_invalid:
                if exc.total_duration < exc.minimum_total:
                    runtime_adjustment = (
                        f"The previous total was {exc.total_duration:g} seconds, which is too short. "
                        "Increase the runtime by lengthening selected cuts within their candidate windows "
                        "and using additional distinct eligible candidates when available."
                    )
                else:
                    runtime_adjustment = (
                        f"The previous total was {exc.total_duration:g} seconds, which is too long. "
                        "Reduce the runtime by shortening selected cuts within their candidate windows."
                    )
                correction = (
                    "Correct the previous JSON edit plan. Its combined clip runtime failed validation: "
                    f"{exc}. Return a complete corrected JSON object with a total clip duration between "
                    f"{minimum_total_runtime:g} and {target_duration_seconds:g} seconds. {runtime_adjustment} "
                    "Every cut must remain between 4 and 18 seconds. Do not use the 8–14 second preference "
                    "when it would violate the total runtime. Do not invent timestamps or add unsupported "
                    "gameplay. Preserve the other valid plan details where possible."
                )
            else:
                correction = (
                    "Correct the previous JSON edit plan. Its clips array violated the required count: "
                    f"{exc}. Return a complete corrected JSON object with between {minimum_clip_count} "
                    f"and {maximum_clip_count} distinct clips. Use only the supplied candidate IDs and "
                    "their source windows. Do not omit the clips array, return an empty array, or exceed "
                    "the maximum. Preserve the other valid plan details where possible."
                )
            messages = messages + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": correction},
            ]

    if response_payload is None or validated_plan is None:
        raise CreativeDirectorError("OpenRouter did not return a valid creative plan after the corrective attempt")
    if autonomous_mode:
        prune_weak_audio_only_clips(validated_plan)
        validated_plan["approval_mode"] = "autonomous_machine"
        validated_plan["human_approval_required"] = False
        # Legacy approval_required now explicitly represents human approval.
        validated_plan["approval_required"] = False
        validated_plan["approval_status"] = "pending_machine_validation"
        stale_phrases = (
            "draft for a human", "not been rendered", "not been approved",
            "not been published", "human approval", "approval required",
        )
        validated_plan["review_notes"] = [
            note for note in validated_plan["review_notes"]
            if not any(phrase in note.casefold() for phrase in stale_phrases)
        ]
        plan_title = validated_plan["plan_title"]
        if "draft" in plan_title.casefold():
            title_parts = [
                part for part in plan_title.split()
                if part.strip("—–-:,.").casefold() != "draft"
            ]
            validated_plan["plan_title"] = " ".join(title_parts).strip("—–-:,. ") or "Autonomous gameplay highlights"
        closing_card = validated_plan["closing_card"]
        if any(phrase in closing_card.casefold() for phrase in ("draft", "human", "review", "no copyrighted music")):
            validated_plan["closing_card"] = "GAMEPLAY HIGHLIGHTS"
    else:
        validated_plan["approval_mode"] = "human"
        validated_plan["human_approval_required"] = True
        validated_plan["approval_required"] = True
        validated_plan["approval_status"] = "pending_human_review"
    usage_summary: dict[str, Any] = {}
    for source_key, target_key in (
        ("prompt_tokens", "prompt_tokens"),
        ("completion_tokens", "completion_tokens"),
        ("total_tokens", "total_tokens"),
        ("cost", "cost_usd"),
    ):
        if source_key in usage_totals:
            usage_summary[target_key] = usage_totals[source_key]

    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "generated_at": _utc_now(),
        "model": str(response_payload.get("model") or model or "openrouter/auto")[:160],
        "usage": usage_summary,
        "plan": validated_plan,
    }
