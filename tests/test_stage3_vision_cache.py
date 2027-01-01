import base64
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app import main


class Stage3VisionCacheTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.original_db_path = main.DB_PATH
        main.DB_PATH = root / "playframe.db"
        main.initialize_database()

        now = main.utc_now()
        lease = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        with main.connect_db() as db:
            db.execute(
                """
                INSERT INTO jobs(
                    id, source_path, source_size, source_mtime_ns, source_fingerprint,
                    game_profile, status, progress, message, created_at, updated_at,
                    claimed_by, lease_expires_at, attempt_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "0123456789abcdef01234567",
                    "gameplay/raw/codm.mp4",
                    1024,
                    123456,
                    "source-fingerprint-for-stage3-cache-test",
                    "auto",
                    "analyzing",
                    70,
                    "Testing Stage 3 cache",
                    now,
                    now,
                    "worker-test",
                    lease,
                    1,
                ),
            )
        self.image = base64.b64encode(b"\\xff\\xd8\\xfffake-jpeg-frame").decode("ascii")
        self.payload = main.WorkerVisionRequest(
            job_id="0123456789abcdef01234567",
            worker_id="worker-test",
            operation="pov_batch",
            prompt="Assess this gameplay frame and return JSON.",
            images=[self.image],
        )

    def tearDown(self):
        main.DB_PATH = self.original_db_path
        self.temporary.cleanup()

    def test_reuses_structured_result_without_storing_sampled_frame(self):
        provider_result = {
            "result": {"assessments": [{"candidate_id": "H001", "assessment": {"verdict": "qualified"}}]},
            "model": "qwen/qwen3.7-flash",
            "usage": {
                "input_tokens": 220,
                "output_tokens": 45,
                "total_tokens": 265,
                "prompt_tokens": 220,
                "completion_tokens": 45,
            },
        }
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-api-key"}):
            with patch.object(main, "evaluate_openrouter_vision", return_value=provider_result) as call:
                first = main.worker_stage3_vision(self.payload)
                second = main.worker_stage3_vision(self.payload)

        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(second["result"], first["result"])
        self.assertEqual(second["usage"]["prompt_tokens"], 0)
        self.assertEqual(second["usage"]["completion_tokens"], 0)
        self.assertEqual(second["cached_original_usage"]["input_tokens"], 220)
        call.assert_called_once()

        with main.connect_db() as db:
            rows = db.execute(
                "SELECT result_json, model, usage_json FROM stage3_vision_cache"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn(self.image, rows[0]["result_json"])
        self.assertNotIn(self.image, rows[0]["usage_json"])

    def test_cloud_batch_has_a_hard_twelve_image_limit(self):
        payload = main.WorkerVisionRequest(
            job_id=self.payload.job_id,
            worker_id=self.payload.worker_id,
            operation="pov_batch",
            prompt=self.payload.prompt,
            images=[self.image] * 13,
        )
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-api-key"}):
            with self.assertRaises(main.HTTPException) as raised:
                main.worker_stage3_vision(payload)
        self.assertEqual(raised.exception.status_code, 413)


if __name__ == "__main__":
    unittest.main()
