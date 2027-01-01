import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker import agent


class WorkerAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.scratch = self.root / "scratch"
        self.media = self.scratch / "jobs" / ("a" * 24) / "gameplay.mp4"
        self.media.parent.mkdir(parents=True)
        self.payload = b"verified local media bytes"
        self.media.write_bytes(self.payload)
        self.worker = agent.Worker.__new__(agent.Worker)
        self.worker.scratch_dir = self.scratch
        self.worker.progress_updates = []
        self.worker.report_job_progress = (
            lambda *args, **kwargs: self.worker.progress_updates.append((args, kwargs))
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_job(self):
        return {
            "id": "a" * 24,
            "source_size": len(self.payload),
            "source_sha256": hashlib.sha256(self.payload).hexdigest(),
            "staged_path": f"jobs/{'a' * 24}/gameplay.mp4",
            "source_path": "gameplay.mp4",
            "game_profile": "auto",
        }

    def test_analysis_report_is_submitted_after_local_checksum_check(self):
        report = {
            "schema_version": 1,
            "candidate_count": 2,
            "candidates": [{"candidate_id": "H001"}, {"candidate_id": "H002"}],
        }
        with patch.object(agent, "analyze_video", return_value=report) as analyze:
            self.worker.analyze_staged_job(self.make_job())

        analyze.assert_called_once()
        final_args, final_kwargs = self.worker.progress_updates[-1]
        self.assertEqual(final_args[1], 100)
        self.assertEqual(final_kwargs["status"], "analyzed")
        self.assertEqual(final_kwargs["analysis_report"], report)

    def test_cloud_vision_failure_does_not_mark_analysis_complete(self):
        job = self.make_job()
        job["stage3_vision_provider"] = "openrouter"
        report = {
            "schema_version": 1,
            "candidate_count": 8,
            "pov_intelligence": {
                "status": "unavailable",
                "evaluated_count": 0,
                "error": "HTTPError: 502 Bad Gateway",
            },
            "candidates": [],
        }
        with patch.object(agent, "analyze_video", return_value=report):
            with self.assertRaisesRegex(
                RuntimeError,
                "OpenRouter Stage 3 vision could not evaluate any candidates",
            ):
                self.worker.analyze_staged_job(job)

        self.assertFalse(
            any(kwargs.get("status") == "analyzed" for _args, kwargs in self.worker.progress_updates)
        )

    def test_analysis_rejects_changed_local_staged_file(self):
        job = self.make_job()
        self.media.write_bytes(b"tampered")
        with patch.object(agent, "analyze_video") as analyze:
            with self.assertRaises(ValueError):
                self.worker.analyze_staged_job(job)
        analyze.assert_not_called()

    def test_analysis_rejects_scratch_path_traversal(self):
        job = self.make_job()
        job["staged_path"] = "../outside.mp4"
        with patch.object(agent, "analyze_video") as analyze:
            with self.assertRaises(ValueError):
                self.worker.analyze_staged_job(job)
        analyze.assert_not_called()


if __name__ == "__main__":
    unittest.main()
