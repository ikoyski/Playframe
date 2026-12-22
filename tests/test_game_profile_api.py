import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


class JobGameProfileApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_dir.name) / "playframe.db"
        self.db_patch = patch.object(main, "DB_PATH", self.database)
        self.db_patch.start()
        main.initialize_database()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def create_job(self):
        result = main.register_job(main.JobRegistration(
            source_path="recording.mp4",
            size_bytes=1234,
            modified_ns=5678,
            game_profile="auto",
        ))
        return result["job"]["id"]

    def test_queued_job_can_select_a_manual_profile(self):
        job_id = self.create_job()
        result = main.update_job_game_profile(
            job_id,
            main.JobGameProfileUpdate(game_profile="codm"),
        )
        self.assertEqual(result["job"]["game_profile"], "codm")
        self.assertEqual(result["job"]["status"], "queued")

    def test_staged_job_can_select_a_profile_before_analysis(self):
        job_id = self.create_job()
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET status='staged', staged_path=?, source_sha256=? WHERE id=?",
                (f"jobs/{job_id}/recording.mp4", "a" * 64, job_id),
            )
        result = main.update_job_game_profile(
            job_id,
            main.JobGameProfileUpdate(game_profile="left_4_dead_2"),
        )
        self.assertEqual(result["job"]["game_profile"], "left_4_dead_2")
        self.assertEqual(result["job"]["status"], "staged")

    def test_profile_is_locked_after_analysis_starts(self):
        job_id = self.create_job()
        with main.connect_db() as db:
            db.execute("UPDATE jobs SET status='analyzing' WHERE id=?", (job_id,))
        with self.assertRaises(HTTPException) as error:
            main.update_job_game_profile(
                job_id,
                main.JobGameProfileUpdate(game_profile="mlbb"),
            )
        self.assertEqual(error.exception.status_code, 409)

    def test_unknown_recording_returns_not_found(self):
        with self.assertRaises(HTTPException) as error:
            main.update_job_game_profile(
                "f" * 24,
                main.JobGameProfileUpdate(game_profile="mlbb"),
            )
        self.assertEqual(error.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
