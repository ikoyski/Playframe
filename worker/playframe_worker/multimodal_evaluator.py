from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .ocr_evaluator import evaluate_candidate_ocr
from .pov_evaluator import evaluate_candidate_pov


def evaluate_candidate_intelligence(
    candidates: list[dict[str, Any]],
    frames: list[Path],
    interval_seconds: float,
    progress: Callable[[int, str], None] | None = None,
    game_profile: str = "generic",
    *,
    stage3_vision_provider: str = "local",
    vision_request: Callable[[str, str, list[str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run local OCR enrichment, then the selected POV vision provider.

    The model stages are deliberately sequential so OCR and Qwen3-VL do not compete
    for the laptop's 4 GB VRAM. OpenRouter requests are made through the server proxy.
    """
    ocr_candidates = [dict(candidate) for candidate in candidates]
    pov_candidates = [dict(candidate) for candidate in candidates]

    # GLM-OCR runs locally first and is allowed to release its model before POV vision.
    ocr_summary = evaluate_candidate_ocr(
        ocr_candidates, frames, interval_seconds
    )

    if stage3_vision_provider == "openrouter":
        if vision_request is None:
            def missing_cloud_request(_operation: str, _prompt: str, _images: list[str]) -> dict[str, Any]:
                raise RuntimeError("OpenRouter Stage 3 vision proxy is unavailable")
            pov_summary = evaluate_candidate_pov(
                pov_candidates, frames, interval_seconds, progress,
                game_profile=game_profile,
                vision_request=missing_cloud_request,
            )
        else:
            pov_summary = evaluate_candidate_pov(
                pov_candidates, frames, interval_seconds, progress,
                game_profile=game_profile,
                vision_request=vision_request,
            )
    elif game_profile == "generic":
        pov_summary = evaluate_candidate_pov(
            pov_candidates, frames, interval_seconds, progress
        )
    else:
        pov_summary = evaluate_candidate_pov(
            pov_candidates, frames, interval_seconds, progress,
            game_profile=game_profile,
        )

    ocr_by_id = {
        str(candidate.get("candidate_id", "")): candidate.get("ocr_intelligence", {})
        for candidate in ocr_candidates
    }
    pov_by_id = {
        str(candidate.get("candidate_id", "")): candidate.get("pov_assessment", {})
        for candidate in pov_candidates
    }
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id", ""))
        candidate["ocr_intelligence"] = ocr_by_id.get(candidate_id, {
            "status": "unavailable",
            "model": None,
            "timestamp_seconds": None,
            "text": "",
        })
        candidate["pov_assessment"] = pov_by_id.get(candidate_id, {
            "status": "unverified",
            "classification": "unclear",
            "verdict": "unverified",
            "score": None,
            "confidence": None,
            "rationale": "No POV assessment was returned.",
            "visible_evidence": [],
        })

    pov_summary["ocr_intelligence"] = ocr_summary
    pov_summary["models"] = {
        "pov_vision": pov_summary.get("model"),
        "ocr": ocr_summary.get("model"),
    }
    pov_summary["stage3_vision_provider"] = stage3_vision_provider
    return pov_summary
