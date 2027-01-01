import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


class JobExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = main.DB_PATH
        self.original_preview_root = main.PREVIEW_ROOT
        main.DB_PATH = Path(self.temp_dir.name) / "playframe.db"
        main.PREVIEW_ROOT = Path(self.temp_dir.name) / "previews"
        main.initialize_database()

        self.worker_id = "test-worker-01"
        main.worker_heartbeat(
            main.WorkerHeartbeat(
                worker_id=self.worker_id,
                name="Test Worker",
                hostname="test-host",
                capabilities={},
                scan_count=1,
            )
        )
        result = main.register_job(
            main.JobRegistration(
                source_path="session-01/gameplay.mp4",
                size_bytes=1234,
                modified_ns=987654321,
                game_profile="auto",
            )
        )
        self.job_id = result["job"]["id"]

    def tearDown(self):
        main.DB_PATH = self.original_db_path
        main.PREVIEW_ROOT = self.original_preview_root
        self.temp_dir.cleanup()


    def test_reprocess_creates_new_attempt_and_blocks_duplicate_active_attempt(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET status='failed', progress=100, message='Original attempt failed' WHERE id=?",
                (self.job_id,),
            )

        result = main.reprocess_job(self.job_id)
        new_job = result["job"]
        self.assertTrue(result["created"])
        self.assertNotEqual(new_job["id"], self.job_id)
        self.assertEqual(new_job["status"], "queued")
        self.assertEqual(new_job["source_path"], "session-01/gameplay.mp4")
        self.assertEqual(new_job["game_profile"], "auto")

        with self.assertRaises(HTTPException) as raised:
            main.reprocess_job(self.job_id)
        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("active processing attempt", raised.exception.detail)

        with main.connect_db() as db:
            rows = db.execute(
                "SELECT id, status FROM jobs ORDER BY created_at"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["id"], self.job_id)
        self.assertEqual(rows[1]["id"], new_job["id"])

    def test_reprocess_is_rejected_while_original_recording_is_active(self):
        with self.assertRaises(HTTPException) as raised:
            main.reprocess_job(self.job_id)
        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("active processing attempt", raised.exception.detail)

    def test_reprocess_is_rejected_while_source_job_is_deleting(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET status='deleting' WHERE id=?",
                (self.job_id,),
            )

        with self.assertRaises(HTTPException) as raised:
            main.reprocess_job(self.job_id)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("active processing attempt", raised.exception.detail)

    def test_initialize_database_migrates_existing_jobs_table(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        columns = (
            "id TEXT PRIMARY KEY, source_path TEXT NOT NULL, source_size INTEGER NOT NULL, "
            "source_mtime_ns INTEGER NOT NULL, source_fingerprint TEXT NOT NULL UNIQUE, "
            "game_profile TEXT NOT NULL DEFAULT 'auto', status TEXT NOT NULL DEFAULT 'queued', "
            "progress REAL NOT NULL DEFAULT 0, message TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL"
        )
        with sqlite3.connect(legacy_path) as db:
            db.execute(f"CREATE TABLE jobs ({columns})")

        main.DB_PATH = legacy_path
        main.initialize_database()
        with main.connect_db() as db:
            migrated_columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}

        self.assertTrue(
            {"claimed_by", "lease_expires_at", "attempt_count", "staged_path", "source_sha256"}
            .issubset(migrated_columns)
        )

    def test_worker_claims_queued_job_and_gets_lease(self):
        job = main.claim_next_job(self.worker_id)

        self.assertEqual(job["id"], self.job_id)
        self.assertEqual(job["status"], "staging")
        self.assertEqual(job["claimed_by"], self.worker_id)
        self.assertEqual(job["attempt_count"], 1)
        self.assertIsNotNone(job["lease_expires_at"])

    def test_second_claim_does_not_claim_same_active_job(self):
        first = main.claim_next_job(self.worker_id)
        second = main.claim_next_job(self.worker_id)

        self.assertEqual(first["id"], self.job_id)
        self.assertIsNone(second)

    def test_expired_lease_returns_job_to_queue_for_retry(self):
        first = main.claim_next_job(self.worker_id)
        with main.connect_db() as db:
            expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            db.execute(
                "UPDATE jobs SET lease_expires_at=? WHERE id=?",
                (expired, self.job_id),
            )

        second = main.claim_next_job(self.worker_id)

        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["status"], "staging")
        self.assertEqual(second["attempt_count"], 2)
        self.assertEqual(second["claimed_by"], self.worker_id)

    def test_offline_worker_cannot_claim(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE workers SET last_seen=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.worker_id),
            )

        with self.assertRaises(HTTPException) as raised:
            main.claim_next_job(self.worker_id)

        self.assertEqual(raised.exception.status_code, 409)

    def test_only_lease_owner_can_report_progress(self):
        main.claim_next_job(self.worker_id)
        payload = main.JobProgressUpdate(
            worker_id="another-worker",
            status="staging",
            progress=25,
            message="Copying source",
        )

        with self.assertRaises(HTTPException) as raised:
            main.update_job_progress(self.job_id, payload)

        self.assertEqual(raised.exception.status_code, 409)

    def test_progress_renews_lease_and_keeps_worker_online(self):
        main.claim_next_job(self.worker_id)
        payload = main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staging",
            progress=45,
            message="Copying source to local SSD",
        )

        job = main.update_job_progress(self.job_id, payload)

        self.assertEqual(job["status"], "staging")
        self.assertEqual(job["progress"], 45)
        self.assertGreater(
            datetime.fromisoformat(job["lease_expires_at"]),
            datetime.now(timezone.utc),
        )
        with main.connect_db() as db:
            worker = db.execute(
                "SELECT status FROM workers WHERE id=?", (self.worker_id,)
            ).fetchone()
        self.assertEqual(worker["status"], "online")

    def test_staged_requires_verified_digest_and_relative_path(self):
        main.claim_next_job(self.worker_id)
        payload = main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staged",
            progress=100,
            message="Source verified",
            staged_path=f"jobs/{self.job_id}/gameplay.mp4",
            source_sha256="a" * 64,
        )

        job = main.update_job_progress(self.job_id, payload)

        self.assertEqual(job["status"], "staged")
        self.assertEqual(job["progress"], 100)
        self.assertEqual(job["source_sha256"], "a" * 64)
        self.assertIsNone(job["lease_expires_at"])

    def test_staged_path_must_belong_to_claimed_job(self):
        main.claim_next_job(self.worker_id)
        payload = main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staged",
            progress=100,
            message="Source verified",
            staged_path=f"jobs/{'b' * 24}/gameplay.mp4",
            source_sha256="a" * 64,
        )

        with self.assertRaises(HTTPException) as raised:
            main.update_job_progress(self.job_id, payload)

        self.assertEqual(raised.exception.status_code, 422)

    def test_staged_rejects_invalid_checksum(self):
        main.claim_next_job(self.worker_id)
        payload = main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staged",
            progress=100,
            message="Source verified",
            staged_path=f"jobs/{self.job_id}/gameplay.mp4",
            source_sha256="z" * 64,
        )

        with self.assertRaises(HTTPException) as raised:
            main.update_job_progress(self.job_id, payload)

        self.assertEqual(raised.exception.status_code, 422)

    def test_staged_rejects_parent_traversal(self):
        main.claim_next_job(self.worker_id)
        payload = main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staged",
            progress=100,
            message="Source verified",
            staged_path="../outside.mp4",
            source_sha256="a" * 64,
        )

        with self.assertRaises(HTTPException) as raised:
            main.update_job_progress(self.job_id, payload)

        self.assertEqual(raised.exception.status_code, 422)


    def test_delete_failed_job_queues_worker_cleanup_and_removes_job_records(self):
        preview_id = "b" * 32
        render_id = "c" * 32
        preview_root = Path(self.temp_dir.name) / "previews"
        preview_root.mkdir()
        main.PREVIEW_ROOT = preview_root
        (preview_root / f"{preview_id}.mp4").write_bytes(b"preview")

        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET status='failed', message='Model failed' WHERE id=?",
                (self.job_id,),
            )
            db.execute(
                """
                INSERT INTO preview_requests(
                    id, job_id, candidate_id, source_start_seconds, source_end_seconds,
                    plan_updated_at, status, created_at, updated_at
                ) VALUES (?, ?, 'H001', 1, 8, 'plan-v1', 'ready', 'now', 'now')
                """,
                (preview_id, self.job_id),
            )
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, 'plan-v1', 'now', '{}', 'failed', 'now', 'now')
                """,
                (render_id, self.job_id),
            )
            db.execute(
                """
                INSERT INTO notification_outbox(
                    event_id, payload_json, status, next_attempt_at, created_at, updated_at
                ) VALUES (?, '{}', 'failed', 'now', 'now', 'now')
                """,
                (f"playframe:{self.job_id}:failed",),
            )

        result = main.delete_failed_job(self.job_id)
        self.assertEqual(result["deletion"]["status"], "queued")
        with main.connect_db() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            self.assertEqual(row["status"], "deleting")

        deletion = main.claim_next_deletion(self.worker_id)
        self.assertEqual(deletion["job_id"], self.job_id)
        self.assertEqual(deletion["preview_ids"], [preview_id])
        self.assertEqual(deletion["render_ids"], [render_id])

        completed = main.complete_job_deletion(
            deletion["id"],
            main.WorkerDeletionUpdate(worker_id=self.worker_id),
        )
        self.assertEqual(completed["status"], "deleted")
        with main.connect_db() as db:
            for table in ("jobs", "preview_requests", "render_requests", "publish_requests", "job_deletion_requests"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM notification_outbox WHERE event_id LIKE ?",
                    (f"playframe:{self.job_id}:%",),
                ).fetchone()[0],
                0,
            )
        self.assertFalse((preview_root / f"{preview_id}.mp4").exists())

    def test_delete_failed_job_is_blocked_when_reprocess_attempt_is_active(self):
        with main.connect_db() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (self.job_id,))
        main.reprocess_job(self.job_id)

        with self.assertRaises(HTTPException) as raised:
            main.delete_failed_job(self.job_id)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("Another processing attempt", raised.exception.detail)

    def test_delete_failed_job_protects_completed_exports(self):
        with main.connect_db() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (self.job_id,))
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, 'plan-v1', 'now', '{}', 'completed', 'now', 'now')
                """,
                ("d" * 32, self.job_id),
            )

        with self.assertRaises(HTTPException) as raised:
            main.delete_failed_job(self.job_id)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("verified export", raised.exception.detail)

    def test_delete_failed_job_rejects_non_failed_jobs(self):
        with self.assertRaises(HTTPException) as raised:
            main.delete_failed_job(self.job_id)
        self.assertEqual(raised.exception.status_code, 409)

    def test_failed_cleanup_can_be_retried(self):
        with main.connect_db() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (self.job_id,))
        first = main.delete_failed_job(self.job_id)
        first_claim = main.claim_next_deletion(self.worker_id)
        main.fail_job_deletion(
            first["deletion"]["id"],
            main.WorkerDeletionUpdate(worker_id=self.worker_id, error="Raw mount unavailable"),
        )

        retry = main.delete_failed_job(self.job_id)
        self.assertEqual(retry["deletion"]["id"], first["deletion"]["id"])
        self.assertEqual(retry["deletion"]["status"], "queued")
        retry_claim = main.claim_next_deletion(self.worker_id)
        self.assertEqual(retry_claim["id"], first_claim["id"])


if __name__ == "__main__":
    unittest.main()
