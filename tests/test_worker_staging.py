import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.agent import Worker


class WorkerStagingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.raw = self.root / "raw"
        self.scratch = self.root / "scratch"
        self.raw.mkdir()
        self.scratch.mkdir()
        self.source = self.raw / "gameplay.mp4"
        self.payload = (b"Playframe staging test data\x00" * 4096)
        self.source.write_bytes(self.payload)

        environment = {
            "PLAYFRAME_API_URL": "https://playframe.invalid",
            "PLAYFRAME_WORKER_TOKEN": "test-token",
            "PLAYFRAME_RAW_DIR": str(self.raw),
            "PLAYFRAME_SCRATCH_DIR": str(self.scratch),
            "PLAYFRAME_WORKER_NAME": "staging-test-worker",
            "PLAYFRAME_MIN_FREE_BYTES": "0",
        }
        with patch.dict(os.environ, environment):
            self.worker = Worker()
        self.worker.raw_dir = self.raw
        self.worker.scratch_dir = self.scratch
        self.worker.min_free_bytes = 0
        self.progress_updates = []
        self.worker.report_job_progress = lambda *args, **kwargs: self.progress_updates.append((args, kwargs))

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_job(self, source_path="gameplay.mp4"):
        stat = self.source.stat()
        return {
            "id": "a" * 24,
            "source_path": source_path,
            "source_size": stat.st_size,
            "source_mtime_ns": stat.st_mtime_ns,
        }

    def test_stage_copies_source_and_verifies_sha256(self):
        original_bytes = self.source.read_bytes()
        original_stat = self.source.stat()

        staged = self.worker.stage_job(self.make_job())

        staged_path = self.scratch / staged["path"]
        self.assertTrue(staged_path.is_file())
        self.assertEqual(staged_path.read_bytes(), original_bytes)
        self.assertEqual(staged["size_bytes"], len(original_bytes))
        self.assertEqual(staged["sha256"], hashlib.sha256(original_bytes).hexdigest())
        self.assertEqual(self.source.read_bytes(), original_bytes)
        self.assertEqual(self.source.stat().st_mtime_ns, original_stat.st_mtime_ns)
        self.assertFalse(staged_path.with_name(staged_path.name + ".part").exists())

    def test_stage_rejects_parent_traversal(self):
        with self.assertRaises(ValueError):
            self.worker.stage_job(self.make_job("../outside.mp4"))

    def test_stage_rejects_source_changed_after_registration(self):
        job = self.make_job()
        self.source.write_bytes(self.payload + b"changed")

        with self.assertRaises(ValueError):
            self.worker.stage_job(job)

    def test_worker_identity_is_stable_for_configured_name(self):
        with patch.dict(os.environ, {"PLAYFRAME_WORKER_NAME": "stable-name"}):
            first = Worker()
            second = Worker()

        self.assertEqual(first.worker_id, second.worker_id)


if __name__ == "__main__":
    unittest.main()
