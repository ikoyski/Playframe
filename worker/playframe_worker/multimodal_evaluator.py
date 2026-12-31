from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
) -> dict[str, Any]:
    """Run focused GLM-OCR enrichment and MiniCPM POV analysis concurrently.

    Each evaluator receives its own candidate dictionaries. Results are merged only
    after both tasks finish, so the models never race while mutating shared candidates.
    """
    ocr_candidates = [dict(candidate) for candidate in candidates]
    pov_candidates = [dict(candidate) for candidate in candidates]

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="playframe-model") as executor:
        if game_profile == "generic":
            pov_future = executor.submit(
                evaluate_candidate_pov,
                pov_candidates,
                frames,
                interval_seconds,
                progress,
            )
        else:
            pov_future = executor.submit(
                evaluate_candidate_pov,
                pov_candidates,
                frames,
                interval_seconds,
                progress,
                game_profile=game_profile,
            )
        ocr_future = executor.submit(
            evaluate_candidate_ocr,
            ocr_candidates,
            frames,
            interval_seconds,
        )
        pov_summary = pov_future.result()
        ocr_summary = ocr_future.result()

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
    return pov_summary
