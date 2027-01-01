import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.agent import Worker


class WorkerDeletionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.raw = self.root / "raw-read-only"
        self.raw_delete = self.root / "raw-delete"
        self.scratch = self.root / "scratch"
        self.output = self.root / "output"
        for directory in (self.raw, self.raw_delete, self.scratch, self.output):
            directory.mkdir()

        self.job_id = "a" * 24
        self.deletion_id = "b" * 32
        self.preview_id = "c" * 32
        self.render_id = "d" * 32

        self.source = self.raw_delete / "session-01" / "gameplay.mp4"
        self.source.parent.mkdir()
        self.source.write_bytes(b"original gameplay bytes")
        stat = self.source.stat()

        (self.scratch / "jobs" / self.job_id).mkdir(parents=True)
        (self.scratch / "jobs" / self.job_id / "gameplay.mp4").write_bytes(b"staged copy")
        (self.scratch / "jobs" / ("e" * 24)).mkdir()
        (self.scratch / "jobs" / ("e" * 24) / "keep.mp4").write_bytes(b"other job")
        (self.scratch / "previews").mkdir()
        (self.scratch / "previews" / f"{self.preview_id}.mp4").write_bytes(b"temporary preview")
        (self.scratch / "renders" / self.render_id).mkdir(parents=True)
        (self.scratch / "renders" / self.render_id / "working.mp4").write_bytes(b"render temp")
        (self.output / ".playframe-staging" / self.render_id).mkdir(parents=True)
        (self.output / ".playframe-staging" / self.render_id / "partial.mp4").write_bytes(b"partial render")

        self.worker = Worker.__new__(Worker)
        self.worker.raw_dir = self.raw
        self.worker.raw_delete_dir = self.raw_delete
        self.worker.scratch_dir = self.scratch
        self.worker.output_dir = self.output
        self.worker.worker_id = "test-worker"
        self.worker.registered = {"session-01/gameplay.mp4"}
        self.worker.observed = {"session-01/gameplay.mp4": (stat.st_size, stat.st_mtime_ns, 1.0)}
        self.deletion = {
            "id": self.deletion_id,
            "job_id": self.job_id,
            "source_path": "session-01/gameplay.mp4",
            "source_size": stat.st_size,
            "source_mtime_ns": stat.st_mtime_ns,
            "preview_ids": [self.preview_id],
            "render_ids": [self.render_id],
        }
        self.calls = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        self.Response = Response
        self.worker.request = self.fake_request

    def tearDown(self):
        self.temp_dir.cleanup()

    def fake_request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if path == "/api/deletions/claim":
            return self.Response({"deletion": self.deletion})
        return self.Response({"status": "ok"})

    def test_deletion_removes_only_target_raw_and_owned_temporary_files(self):
        # The normal intake mount remains untouched/read-only; deletion uses its dedicated mount.
        self.worker.process_one_deletion()

        self.assertFalse(self.source.exists())
        self.assertFalse((self.scratch / "jobs" / self.job_id).exists())
        self.assertTrue((self.scratch / "jobs" / ("e" * 24) / "keep.mp4").exists())
        self.assertFalse((self.scratch / "previews" / f"{self.preview_id}.mp4").exists())
        self.assertFalse((self.scratch / "renders" / self.render_id).exists())
        self.assertFalse((self.output / ".playframe-staging" / self.render_id).exists())
        self.assertTrue(self.raw.is_dir())
        self.assertEqual(self.worker.registered, set())
        self.assertEqual(self.worker.observed, {})
        self.assertEqual(self.calls[-1][1], f"/api/deletions/{self.deletion_id}/complete")

    def test_deletion_refuses_to_remove_raw_file_if_identity_changed(self):
        self.source.write_bytes(b"changed gameplay bytes")
        os.utime(self.source, ns=(self.source.stat().st_atime_ns, self.deletion["source_mtime_ns"] + 10_000_000))

        self.worker.process_one_deletion()

        self.assertTrue(self.source.exists())
        self.assertTrue((self.scratch / "jobs" / self.job_id / "gameplay.mp4").exists())
        self.assertEqual(self.calls[-1][1], f"/api/deletions/{self.deletion_id}/fail")
        self.assertIn("Raw source changed", self.calls[-1][2]["json"]["error"])

    def test_deletion_rejects_path_traversal(self):
        self.deletion["source_path"] = "../outside.mp4"

        self.worker.process_one_deletion()

        self.assertTrue(self.source.exists())
        self.assertEqual(self.calls[-1][1], f"/api/deletions/{self.deletion_id}/fail")
        self.assertIn("unsafe raw source path", self.calls[-1][2]["json"]["error"])

    def test_missing_raw_source_is_treated_as_already_removed(self):
        self.source.unlink()

        self.worker.process_one_deletion()

        self.assertEqual(self.calls[-1][1], f"/api/deletions/{self.deletion_id}/complete")
        self.assertFalse((self.scratch / "jobs" / self.job_id).exists())


if __name__ == "__main__":
    unittest.main()
