import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from savage_worker import agent


class WorkerPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.scratch = Path(self.temp_dir.name) / "scratch"
        self.job_id = "a" * 24
        self.preview_id = "b" * 32
        self.source = self.scratch / "jobs" / self.job_id / "gameplay.mp4"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"verified local recording bytes")
        self.worker = agent.Worker.__new__(agent.Worker)
        self.worker.scratch_dir = self.scratch
        self.worker.worker_id = "preview-worker"
        self.worker.request_calls = []

    def tearDown(self):
        self.temp_dir.cleanup()

    def preview_payload(self, **overrides):
        payload = {
            "id": self.preview_id,
            "job_id": self.job_id,
            "candidate_id": "H001",
            "staged_path": f"jobs/{self.job_id}/gameplay.mp4",
            "source_size": self.source.stat().st_size,
            "source_start_seconds": 108.0,
            "source_end_seconds": 120.0,
        }
        payload.update(overrides)
        return payload

    def fake_ffmpeg(self, command, **kwargs):
        output = Path(command[-1])
        output.write_bytes(b"\\x00\\x00\\x00\\x18ftypisom\\x00\\x00\\x00\\x00")
        return None

    def test_preview_uses_verified_scratch_path_and_short_low_resolution_cut(self):
        with patch.object(agent.subprocess, "run", side_effect=self.fake_ffmpeg) as run:
            output = self.worker.build_preview_file(self.preview_payload())

        self.assertTrue(output.is_file())
        self.assertEqual(output.parent, self.scratch / "previews")
        command = run.call_args.args[0]
        self.assertIn("-ss", command)
        self.assertEqual(command[command.index("-ss") + 1], "108.000")
        self.assertEqual(command[command.index("-t") + 1], "12.000")
        self.assertIn("scale=640:360:force_original_aspect_ratio=decrease", command)
        self.assertIn("libx264", command)
        self.assertIn("+faststart", command)
        self.assertEqual(Path(command[command.index("-i") + 1]), self.source)
        output.unlink()

    def test_preview_rejects_path_traversal_and_wrong_job_directory(self):
        unsafe = self.preview_payload(staged_path=f"jobs/{self.job_id}/../../outside.mp4")
        with patch.object(agent.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "unsafe staged preview path"):
                self.worker.build_preview_file(unsafe)
        run.assert_not_called()

        wrong_job = self.preview_payload(staged_path=f"jobs/{'c' * 24}/gameplay.mp4")
        with patch.object(agent.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "unsafe staged preview path"):
                self.worker.build_preview_file(wrong_job)
        run.assert_not_called()

    def test_preview_rejects_cut_outside_supported_duration(self):
        too_long = self.preview_payload(source_end_seconds=130.0)
        with patch.object(agent.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "4–18 second"):
                self.worker.build_preview_file(too_long)
        run.assert_not_called()

    def test_process_preview_uploads_proxy_and_cleans_local_file(self):
        preview = self.preview_payload()
        output = self.scratch / "previews" / f"{self.preview_id}.mp4"
        output.parent.mkdir(parents=True)
        output.write_bytes(b"\\x00\\x00\\x00\\x18ftypisom\\x00\\x00\\x00\\x00")

        class Response:
            def json(self):
                return {"preview": preview}

        def request(method, path, **kwargs):
            self.worker.request_calls.append((method, path, kwargs))
            if path == "/api/previews/claim":
                return Response()
            return Response()

        self.worker.request = request
        self.worker.build_preview_file = lambda _preview: output

        self.worker.process_one_preview()

        self.assertFalse(output.exists())
        self.assertEqual(len(self.worker.request_calls), 2)
        method, path, kwargs = self.worker.request_calls[1]
        self.assertEqual(method, "POST")
        self.assertEqual(path, f"/api/previews/{self.preview_id}/complete")
        self.assertEqual(kwargs["params"], {"worker_id": self.worker.worker_id})
        self.assertEqual(kwargs["headers"]["Content-Type"], "video/mp4")
        self.assertEqual(kwargs["timeout"], 90)
        self.assertFalse(kwargs["data"].closed)


if __name__ == "__main__":
    unittest.main()
