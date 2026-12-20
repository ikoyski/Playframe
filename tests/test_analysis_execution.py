import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


class AnalysisExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = main.DB_PATH
        main.DB_PATH = Path(self.temp_dir.name) / "savageeditor.db"
        main.initialize_database()
        self.worker_id = "analysis-worker"
        main.worker_heartbeat(
            main.WorkerHeartbeat(
                worker_id=self.worker_id,
                name="Analysis Worker",
                hostname="analysis-host",
                capabilities={},
                scan_count=1,
            )
        )
        registered = main.register_job(
            main.JobRegistration(
                source_path="mlbb/gameplay.mp4",
                size_bytes=2048,
                modified_ns=123456789,
                game_profile="auto",
            )
        )
        self.job_id = registered["job"]["id"]

    def tearDown(self):
        main.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def stage_job(self):
        claimed = main.claim_next_job(self.worker_id)
        self.assertEqual(claimed["status"], "staging")
        payload = main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staged",
            progress=100,
            message="Local source verified",
            staged_path=f"jobs/{self.job_id}/gameplay.mp4",
            source_sha256="a" * 64,
        )
        return main.update_job_progress(self.job_id, payload)

    def test_staged_job_is_claimed_for_analysis_by_owning_worker(self):
        self.stage_job()

        claimed = main.claim_next_job(self.worker_id)

        self.assertEqual(claimed["id"], self.job_id)
        self.assertEqual(claimed["status"], "analyzing")
        self.assertEqual(claimed["analysis_attempt_count"], 1)
        self.assertEqual(claimed["staged_path"], f"jobs/{self.job_id}/gameplay.mp4")
        self.assertIsNotNone(claimed["lease_expires_at"])

    def test_other_worker_cannot_claim_machine_local_staged_media(self):
        self.stage_job()
        other_worker = "different-laptop"
        main.worker_heartbeat(
            main.WorkerHeartbeat(
                worker_id=other_worker,
                name="Different Laptop",
                hostname="other-host",
                capabilities={},
                scan_count=0,
            )
        )

        self.assertIsNone(main.claim_next_job(other_worker))

    def test_analysis_progress_renews_lease_and_report_is_persisted(self):
        self.stage_job()
        main.claim_next_job(self.worker_id)
        progress = main.update_job_progress(
            self.job_id,
            main.JobProgressUpdate(
                worker_id=self.worker_id,
                status="analyzing",
                progress=55,
                message="Reading sampled gameplay frames",
            ),
        )

        self.assertEqual(progress["status"], "analyzing")
        self.assertEqual(progress["progress"], 55)
        self.assertGreater(
            datetime.fromisoformat(progress["lease_expires_at"]),
            datetime.now(timezone.utc),
        )

        report = {
            "schema_version": 1,
            "candidate_count": 1,
            "candidates": [{"candidate_id": "H001", "confidence": 0.91}],
        }
        analyzed = main.update_job_progress(
            self.job_id,
            main.JobProgressUpdate(
                worker_id=self.worker_id,
                status="analyzed",
                progress=100,
                message="Analysis complete",
                analysis_report=report,
            ),
        )

        self.assertEqual(analyzed["status"], "analyzed")
        self.assertEqual(analyzed["progress"], 100)
        self.assertEqual(analyzed["analysis_report"], report)
        self.assertIsNone(analyzed["lease_expires_at"])

    def test_analysis_rejects_unknown_report_schema(self):
        self.stage_job()
        main.claim_next_job(self.worker_id)

        with self.assertRaises(HTTPException) as raised:
            main.update_job_progress(
                self.job_id,
                main.JobProgressUpdate(
                    worker_id=self.worker_id,
                    status="analyzed",
                    progress=100,
                    message="Analysis complete",
                    analysis_report={"schema_version": 99, "candidates": []},
                ),
            )

        self.assertEqual(raised.exception.status_code, 422)

    def test_expired_analysis_lease_returns_to_staged_and_retries_same_worker(self):
        self.stage_job()
        first = main.claim_next_job(self.worker_id)
        with main.connect_db() as db:
            expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            db.execute(
                "UPDATE jobs SET lease_expires_at=? WHERE id=?",
                (expired, self.job_id),
            )

        second = main.claim_next_job(self.worker_id)

        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["status"], "analyzing")
        self.assertEqual(second["analysis_attempt_count"], 2)
        self.assertEqual(second["staged_path"], f"jobs/{self.job_id}/gameplay.mp4")

    def test_analysis_report_size_is_bounded(self):
        self.stage_job()
        main.claim_next_job(self.worker_id)
        report = {
            "schema_version": 1,
            "candidates": [],
            "debug_text": "x" * (513 * 1024),
        }

        with self.assertRaises(HTTPException) as raised:
            main.update_job_progress(
                self.job_id,
                main.JobProgressUpdate(
                    worker_id=self.worker_id,
                    status="analyzed",
                    progress=100,
                    message="Analysis complete",
                    analysis_report=report,
                ),
            )

        self.assertEqual(raised.exception.status_code, 413)


if __name__ == "__main__":
    unittest.main()
