import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app import main
from app.publishing import decrypt_secret, encrypt_secret


class YouTubePublishingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_dir.name) / "playframe.db"
        self.db_patch = patch.object(main, "DB_PATH", self.database)
        self.db_patch.start()
        self.env_patch = patch.dict(os.environ, {
            "PLAYFRAME_OAUTH_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
            "PLAYFRAME_YOUTUBE_CLIENT_ID": "test-client-id",
            "PLAYFRAME_YOUTUBE_CLIENT_SECRET": "test-client-secret",
            "PLAYFRAME_YOUTUBE_REDIRECT_URI": "https://studio.example.test/api/integrations/youtube/callback",
        })
        self.env_patch.start()
        main.initialize_database()
        now = main.utc_now()
        with main.connect_db() as db:
            db.execute(
                "INSERT INTO workers(id, name, hostname, status, capabilities_json, scan_count, last_seen) "
                "VALUES ('worker-1', 'worker-1', 'test-host', 'online', '{}', 0, ?)",
                (now,),
            )
        self.job_id = main.register_job(main.JobRegistration(
            source_path="capture/gameplay.mp4",
            size_bytes=4096,
            modified_ns=123456,
            game_profile="auto",
        ))["job"]["id"]
        self.render_id = "a" * 32
        self.manifest = {
            "output_file": "capture-gameplay-12345678/export-v01-1080x1920.mp4",
            "size_bytes": 4096,
            "sha256": "a" * 64,
            "duration_seconds": 57.0,
            "width": 1080,
            "height": 1920,
            "codec": "h264",
            "resolution": "1080x1920",
            "platforms": ["youtube_shorts"],
        }
        self.plan = {
            "plan": {
                "plan_title": "Last Second Clutch",
                "post_caption": "That escape was closer than it looked.",
            }
        }
        now = main.utc_now()
        with main.connect_db() as db:
            db.execute(
                """
                INSERT INTO platform_accounts(
                    platform, account_label, refresh_token_encrypted, scopes, connected_at, updated_at
                ) VALUES ('youtube_shorts', 'Test channel', ?, 'youtube.upload youtube.readonly', ?, ?)
                """,
                (encrypt_secret("refresh-token-secret"), now, now),
            )
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json, status,
                    output_manifest_json, export_version, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'completed', ?, 1, ?, ?, ?)
                """,
                (
                    self.render_id, self.job_id, now, now, json.dumps(self.plan),
                    json.dumps(self.manifest), now, now, now,
                ),
            )

    def tearDown(self):
        self.env_patch.stop()
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_oauth_credential_encryption_round_trips(self):
        encrypted = encrypt_secret("sensitive-refresh-token")
        self.assertNotEqual(encrypted, "sensitive-refresh-token")
        self.assertEqual(decrypt_secret(encrypted), "sensitive-refresh-token")

    def test_queue_only_accepts_verified_completed_export_and_is_idempotent(self):
        with main.connect_db() as db:
            render = db.execute("SELECT * FROM render_requests WHERE id=?", (self.render_id,)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            first = main._queue_youtube_upload(db, render, job, self.manifest, now=main.utc_now())
            second = main._queue_youtube_upload(db, render, job, self.manifest, now=main.utc_now())
            count = db.execute("SELECT COUNT(*) FROM publish_requests").fetchone()[0]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(count, 1)
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["privacy_status"], "private")
        self.assertEqual(first["title"], "Last Second Clutch")
        self.assertIn("#Shorts", first["description"])

    def test_queue_refuses_when_channel_is_not_connected(self):
        with main.connect_db() as db:
            db.execute("DELETE FROM platform_accounts WHERE platform='youtube_shorts'")
            render = db.execute("SELECT * FROM render_requests WHERE id=?", (self.render_id,)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            with self.assertRaises(main.HTTPException) as error:
                main._queue_youtube_upload(db, render, job, self.manifest, now=main.utc_now())
        self.assertEqual(error.exception.status_code, 409)

    def test_claim_returns_short_lived_access_token_and_decrypted_session(self):
        with main.connect_db() as db:
            render = db.execute("SELECT * FROM render_requests WHERE id=?", (self.render_id,)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            queued = main._queue_youtube_upload(db, render, job, self.manifest, now=main.utc_now())
        with patch.object(main, "refresh_google_access_token", return_value={"access_token": "ephemeral-access-token"}):
            claim = main.claim_next_youtube_publish(main.WorkerPublishClaimRequest(worker_id="worker-1"))
        self.assertEqual(claim["id"], queued["id"])
        self.assertEqual(claim["mode"], "upload")
        self.assertEqual(claim["access_token"], "ephemeral-access-token")
        self.assertNotIn("refresh_token", claim)

    def test_upload_session_is_encrypted_before_storage(self):
        with main.connect_db() as db:
            render = db.execute("SELECT * FROM render_requests WHERE id=?", (self.render_id,)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            queued = main._queue_youtube_upload(db, render, job, self.manifest, now=main.utc_now())
        with patch.object(main, "refresh_google_access_token", return_value={"access_token": "ephemeral-access-token"}):
            main.claim_next_youtube_publish(main.WorkerPublishClaimRequest(worker_id="worker-1"))
        session_url = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=private-session"
        main.save_youtube_upload_session(
            queued["id"],
            main.WorkerPublishSessionRequest(worker_id="worker-1", session_url=session_url),
        )
        with main.connect_db() as db:
            stored = db.execute(
                "SELECT upload_session_encrypted FROM publish_requests WHERE id=?",
                (queued["id"],),
            ).fetchone()["upload_session_encrypted"]
        self.assertNotIn(session_url, stored)
        self.assertEqual(decrypt_secret(stored), session_url)

    def test_uploaded_video_transitions_to_processing_then_completed(self):
        with main.connect_db() as db:
            render = db.execute("SELECT * FROM render_requests WHERE id=?", (self.render_id,)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            queued = main._queue_youtube_upload(db, render, job, self.manifest, now=main.utc_now())
        with patch.object(main, "refresh_google_access_token", return_value={"access_token": "token"}):
            main.claim_next_youtube_publish(main.WorkerPublishClaimRequest(worker_id="worker-1"))
        uploaded = main.mark_youtube_uploaded(
            queued["id"],
            main.WorkerPublishUploadedRequest(worker_id="worker-1", video_id="youtube-video-id"),
        )
        self.assertEqual(uploaded["status"], "processing")
        with main.connect_db() as db:
            db.execute(
                "UPDATE publish_requests SET claimed_by=?, lease_expires_at=? WHERE id=?",
                ("worker-1", "2999-01-01T00:00:00+00:00", queued["id"]),
            )
        completed = main.update_youtube_processing_status(
            queued["id"],
            main.WorkerPublishStatusRequest(
                worker_id="worker-1",
                processing_status="succeeded",
                privacy_status="private",
                message="YouTube finished processing the Short",
            ),
        )
        self.assertEqual(completed["status"], "completed")

    def test_default_upload_settings_are_safe(self):
        with main.connect_db() as db:
            db.execute("DELETE FROM platform_accounts WHERE platform='youtube_shorts'")
        settings = main.get_settings()
        self.assertFalse(settings["youtube_auto_upload"])
        self.assertEqual(settings["youtube_privacy_status"], "private")
        self.assertFalse(settings["youtube_connected"])


if __name__ == "__main__":
    unittest.main()
