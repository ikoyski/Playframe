from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

import requests


DEFAULT_MAX_CANDIDATES = 12
DEFAULT_TIMEOUT_SECONDS = 60
MAX_TEXT_CHARS = 4000


def _unavailable(status: str, model: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "model": model,
        "timestamp_seconds": None,
        "text": "",
    }


def _bounded_int(value: str | None, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(parsed, maximum))


def _peak_frame(candidate: dict[str, Any], frames: list[Path], interval_seconds: float) -> tuple[Path | None, float | None]:
    if not frames:
        return None, None
    try:
        peak = max(0.0, float(candidate.get("peak_seconds", candidate.get("start_seconds", 0.0))))
    except (TypeError, ValueError):
        peak = 0.0
    interval = max(float(interval_seconds), 0.1)
    index = max(0, min(len(frames) - 1, int(round(peak / interval))))
    return frames[index], round(index * interval, 2)


def evaluate_candidate_ocr(
    candidates: list[dict[str, Any]],
    frames: list[Path],
    interval_seconds: float,
) -> dict[str, Any]:
    """Enrich detected candidates with local GLM-OCR text from each candidate's peak frame.

    Tesseract remains the broad, inexpensive pass that discovers OCR events across the
    recording. GLM-OCR is a focused second pass and never creates or qualifies candidates.
    """
    endpoint = (
        os.getenv("PLAYFRAME_OCR_VISION_URL", "").strip()
        or os.getenv("PLAYFRAME_POV_VISION_URL", "").strip()
    )
    model = os.getenv("PLAYFRAME_OCR_VISION_MODEL", "").strip()
    if not endpoint or not model:
        for candidate in candidates:
            candidate["ocr_intelligence"] = _unavailable("not_configured")
        return {
            "provider": "local_ollama",
            "status": "not_configured",
            "model": None,
            "evaluated_count": 0,
            "failed_count": 0,
            "not_evaluated_count": len(candidates),
        }

    max_candidates = _bounded_int(
        os.getenv("PLAYFRAME_OCR_VISION_MAX_CANDIDATES"),
        DEFAULT_MAX_CANDIDATES,
        1,
        30,
    )
    timeout = _bounded_int(
        os.getenv("PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS"),
        DEFAULT_TIMEOUT_SECONDS,
        10,
        240,
    )
    ranked = sorted(
        candidates,
        key=lambda item: (
            -_safe_confidence(item.get("confidence")),
            _safe_float(item.get("start_seconds")),
        ),
    )
    selected_ids = {str(item.get("candidate_id", "")) for item in ranked[:max_candidates]}
    evaluated = failed = not_evaluated = 0

    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id", ""))
        if candidate_id not in selected_ids:
            candidate["ocr_intelligence"] = _unavailable("not_evaluated", model)
            not_evaluated += 1
            continue

        frame, timestamp = _peak_frame(candidate, frames, interval_seconds)
        if frame is None:
            candidate["ocr_intelligence"] = _unavailable("no_frames", model)
            failed += 1
            continue

        try:
            image = base64.b64encode(frame.read_bytes()).decode("ascii")
            response = requests.post(
                endpoint,
                json={
                    "model": model,
                    "prompt": "Text Recognition:",
                    "images": [image],
                    "stream": False,
                    "options": {"temperature": 0, "num_predict": 512},
                },
                timeout=timeout,
            )
            response.raise_for_status()
            body = response.json()
            text = body.get("response", "") if isinstance(body, dict) else ""
            if not isinstance(text, str):
                raise ValueError("GLM-OCR response did not contain text")
            candidate["ocr_intelligence"] = {
                "status": "evaluated" if text.strip() else "empty",
                "model": model,
                "timestamp_seconds": timestamp,
                "text": text.strip()[:MAX_TEXT_CHARS],
            }
            evaluated += 1
        except (OSError, requests.RequestException, ValueError, TypeError, KeyError) as exc:
            candidate["ocr_intelligence"] = {
                **_unavailable("failed", model),
                "error": type(exc).__name__,
            }
            failed += 1

    if failed == 0 and not_evaluated == 0:
        status = "complete"
    elif evaluated:
        status = "partial"
    else:
        status = "unavailable"

    return {
        "provider": "local_ollama",
        "status": status,
        "model": model,
        "evaluated_count": evaluated,
        "failed_count": failed,
        "not_evaluated_count": not_evaluated,
    }


def _safe_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if 0.0 <= number <= 1.0 else 0.0


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
