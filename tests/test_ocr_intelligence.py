import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.ocr_evaluator import evaluate_candidate_ocr
from playframe_worker.multimodal_evaluator import evaluate_candidate_intelligence


class FakeOCRResponse:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        return None

    def json(self):
        return {"response": self.text}


class OCRIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.candidate = {
            "candidate_id": "H001",
            "confidence": 0.92,
            "start_seconds": 10.0,
            "end_seconds": 40.0,
            "peak_seconds": 22.0,
        }

    def test_missing_configuration_leaves_ocr_unconfigured(self):
        candidate = dict(self.candidate)
        with patch.dict(os.environ, {
            "PLAYFRAME_OCR_VISION_URL": "",
            "PLAYFRAME_POV_VISION_URL": "",
            "PLAYFRAME_OCR_VISION_MODEL": "",
        }):
            summary = evaluate_candidate_ocr([candidate], [], 3.0)

        self.assertEqual(summary["status"], "not_configured")
        self.assertEqual(candidate["ocr_intelligence"]["status"], "not_configured")

    def test_extracts_text_from_candidate_peak_frame(self):
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(12):
                frame = Path(temporary) / f"frame-{index + 1:05d}.jpg"
                frame.write_bytes(f"frame-{index}".encode("ascii"))
                frames.append(frame)

            candidate = dict(self.candidate)
            with patch.dict(os.environ, {
                "PLAYFRAME_POV_VISION_URL": "http://127.0.0.1:11434/api/generate",
                "PLAYFRAME_OCR_VISION_MODEL": "glm-ocr:q8_0",
                "PLAYFRAME_OCR_VISION_MAX_CANDIDATES": "12",
            }):
                with patch(
                    "playframe_worker.ocr_evaluator.requests.post",
                    return_value=FakeOCRResponse("HAS SLAIN\\n+104\\n116"),
                ) as post:
                    summary = evaluate_candidate_ocr([candidate], frames, 3.0)

        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["evaluated_count"], 1)
        self.assertEqual(candidate["ocr_intelligence"]["status"], "evaluated")
        self.assertEqual(candidate["ocr_intelligence"]["timestamp_seconds"], 21.0)
        self.assertIn("HAS SLAIN", candidate["ocr_intelligence"]["text"])
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "glm-ocr:q8_0")
        self.assertEqual(payload["prompt"], "Text Recognition:")
        self.assertEqual(len(payload["images"]), 1)

    def test_model_limit_marks_unprocessed_candidates(self):
        candidates = [dict(self.candidate, candidate_id=f"H{index:03d}", confidence=1.0 - index / 10)
                      for index in range(1, 4)]
        with tempfile.TemporaryDirectory() as temporary:
            frames = []
            for index in range(12):
                frame = Path(temporary) / f"frame-{index + 1:05d}.jpg"
                frame.write_bytes(b"frame")
                frames.append(frame)
            with patch.dict(os.environ, {
                "PLAYFRAME_POV_VISION_URL": "http://127.0.0.1:11434/api/generate",
                "PLAYFRAME_OCR_VISION_MODEL": "glm-ocr:q8_0",
                "PLAYFRAME_OCR_VISION_MAX_CANDIDATES": "1",
            }):
                with patch(
                    "playframe_worker.ocr_evaluator.requests.post",
                    return_value=FakeOCRResponse("HAS SLAIN"),
                ):
                    summary = evaluate_candidate_ocr(candidates, frames, 3.0)

        self.assertEqual(summary["evaluated_count"], 1)
        self.assertEqual(summary["not_evaluated_count"], 2)
        self.assertEqual(candidates[0]["ocr_intelligence"]["status"], "evaluated")
        self.assertEqual(candidates[1]["ocr_intelligence"]["status"], "not_evaluated")

    def test_glm_ocr_and_pov_are_run_concurrently_and_merged(self):
        import threading

        barrier = threading.Barrier(2)
        candidates = [dict(self.candidate)]

        def fake_pov(items, frames, interval, progress=None):
            barrier.wait(timeout=2)
            items[0]["pov_assessment"] = {
                "status": "evaluated",
                "classification": "direct_combat",
                "verdict": "needs_review",
                "score": 61,
                "confidence": 0.7,
                "rationale": "Visible action needs further review.",
                "visible_evidence": [],
            }
            return {"status": "complete", "model": "openbmb/minicpm-v4.7:1b"}

        def fake_ocr(items, frames, interval):
            barrier.wait(timeout=2)
            items[0]["ocr_intelligence"] = {
                "status": "evaluated",
                "model": "glm-ocr:q8_0",
                "timestamp_seconds": 21.0,
                "text": "HAS SLAIN",
            }
            return {"status": "complete", "model": "glm-ocr:q8_0"}

        with patch("playframe_worker.multimodal_evaluator.evaluate_candidate_pov", side_effect=fake_pov), patch(
            "playframe_worker.multimodal_evaluator.evaluate_candidate_ocr", side_effect=fake_ocr
        ):
            summary = evaluate_candidate_intelligence(candidates, [], 3.0)

        self.assertEqual(summary["status"], "complete")
        self.assertEqual(candidates[0]["pov_assessment"]["classification"], "direct_combat")
        self.assertEqual(candidates[0]["ocr_intelligence"]["text"], "HAS SLAIN")
        self.assertEqual(summary["models"]["ocr"], "glm-ocr:q8_0")


if __name__ == "__main__":
    unittest.main()
