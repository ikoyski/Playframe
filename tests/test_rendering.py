import json
import sqlite3
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


def approved_plan_record():
    return {
        "schema_version": main.PLAN_SCHEMA_VERSION,
        "generated_at": "2026-12-21T00:00:00+00:00",
        "model": "test/model",
        "usage": {},
        "plan": {
            "target_duration_seconds": 60,
            "plan_title": "Verified render plan",
            "target_platforms": ["tiktok", "youtube_shorts"],
            "output_resolution": "720x1280",
            "total_source_duration_seconds": 48,
            "clips": [
                {"candidate_id": "H001", "order": 1, "source_start_seconds": 100, "source_end_seconds": 118, "visual_effect": "punch", "transition_effect": "cut"},
                {"candidate_id": "H002", "order": 2, "source_start_seconds": 208, "source_end_seconds": 226, "visual_effect": "clean", "transition_effect": "crossfade"},
                {"candidate_id": "H003", "order": 3, "source_start_seconds": 310, "source_end_seconds": 322, "visual_effect": "cinematic", "transition_effect": "flash"},
            ],
            "approval_required": True,
            "rendering_enabled": False,
        },
    }


def analysis_report():
    return {
        "schema_version": 1,
        "candidates": [
            {"candidate_id": "H001", "start_seconds": 98, "end_seconds": 122},
            {"candidate_id": "H002", "start_seconds": 206, "end_seconds": 230},
            {"candidate_id": "H003", "start_seconds": 308, "end_seconds": 326},
        ],
    }


class ApprovedRenderingApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = main.DB_PATH
        self.original_preview = main.PREVIEW_ROOT
        self.original_enabled = main.RENDERING_ENABLED
        main.DB_PATH = Path(self.temp_dir.name) / "playframe.db"
        main.PREVIEW_ROOT = Path(self.temp_dir.name) / "previews"
        main.RENDERING_ENABLED = True
        main.initialize_database()
        self.worker_id = "render-worker"
        main.worker_heartbeat(
            main.WorkerHeartbeat(
                worker_id=self.worker_id,
                name="Render Worker",
                hostname="render-host",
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
        self.prepare_analyzed_job()
        self.install_approved_plan()

    def tearDown(self):
        main.DB_PATH = self.original_db
        main.PREVIEW_ROOT = self.original_preview
        main.RENDERING_ENABLED = self.original_enabled
        self.temp_dir.cleanup()

    def prepare_analyzed_job(self):
        main.claim_next_job(self.worker_id)
        main.update_job_progress(
            self.job_id,
            main.JobProgressUpdate(
                worker_id=self.worker_id,
                status="staged",
                progress=100,
                message="Local source verified",
                staged_path=f"jobs/{self.job_id}/gameplay.mp4",
                source_sha256="a" * 64,
            ),
        )
        main.claim_next_job(self.worker_id)
        main.update_job_progress(
            self.job_id,
            main.JobProgressUpdate(
                worker_id=self.worker_id,
                status="analyzed",
                progress=100,
                message="Analysis complete",
                analysis_report=analysis_report(),
            ),
        )

    def install_approved_plan(self):
        self.plan_record = approved_plan_record()
        self.plan_updated_at = main.utc_now()
        with main.connect_db() as db:
            db.execute(
                """
                UPDATE jobs
                   SET creative_plan_json=?, creative_plan_updated_at=?,
                       creative_plan_approval='pending', creative_plan_reviewed_json='[]',
                       creative_plan_approved_at=NULL
                 WHERE id=?
                """,
                (
                    json.dumps(self.plan_record, separators=(",", ":")),
                    self.plan_updated_at,
                    self.job_id,
                ),
            )
            for index, candidate_id in enumerate(("H001", "H002", "H003")):
                db.execute(
                    """
                    INSERT INTO preview_requests(
                        id, job_id, candidate_id, source_start_seconds, source_end_seconds,
                        plan_updated_at, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'ready', ?, ?)
                    """,
                    (
                        f"{index + 1:032x}",
                        self.job_id,
                        candidate_id,
                        100.0,
                        110.0,
                        self.plan_updated_at,
                        main.utc_now(),
                        main.utc_now(),
                    ),
                )
        main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=["H001", "H002", "H003"],
            ),
        )

    def test_dashboard_counts_render_queue_and_verified_exports_separately(self):
        queued = main.request_job_render(self.job_id)["render"]

        dashboard = main.dashboard_data()
        self.assertEqual(dashboard["counts"]["render_queue"], 1)
        self.assertEqual(dashboard["counts"]["rendered"], 0)
        self.assertNotIn("completed", dashboard["counts"])

        with main.connect_db() as db:
            db.execute(
                """
                UPDATE render_requests
                   SET status='completed', progress=100, output_manifest_json=?,
                       completed_at=?, updated_at=?
                 WHERE id=?
                """,
                (
                    json.dumps({
                        "output_file": (
                            f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}"
                            "/export-v01-720x1280.mp4"
                        ),
                        "sha256": "b" * 64,
                    }),
                    main.utc_now(),
                    main.utc_now(),
                    queued["id"],
                ),
            )

        dashboard = main.dashboard_data()
        self.assertEqual(dashboard["counts"]["render_queue"], 0)
        self.assertEqual(dashboard["counts"]["rendered"], 1)
        self.assertNotIn(self.job_id, [job["id"] for job in dashboard["recent_jobs"]])

    def test_legacy_approved_plan_must_be_regenerated_for_effects_schema(self):
        legacy = json.loads(json.dumps(self.plan_record))
        legacy["schema_version"] = main.PLAN_SCHEMA_VERSION - 1
        for clip in legacy["plan"]["clips"]:
            clip.pop("visual_effect", None)
            clip.pop("transition_effect", None)
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET creative_plan_json=? WHERE id=?",
                (json.dumps(legacy, separators=(",", ":")), self.job_id),
            )
        with self.assertRaisesRegex(HTTPException, "creative-effects schema"):
            main.request_job_render(self.job_id)

    def test_rendering_is_disabled_by_default_and_api_enforces_server_gate(self):
        main.RENDERING_ENABLED = False
        with self.assertRaises(HTTPException) as raised:
            main.request_job_render(self.job_id)
        self.assertEqual(raised.exception.status_code, 503)

    def test_only_current_approved_reviewed_plan_can_be_queued(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET creative_plan_approval='pending', creative_plan_approved_at=NULL WHERE id=?",
                (self.job_id,),
            )
        with self.assertRaises(HTTPException) as unapproved:
            main.request_job_render(self.job_id)
        self.assertEqual(unapproved.exception.status_code, 409)

        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET creative_plan_approval='approved', creative_plan_approved_at=? WHERE id=?",
                (main.utc_now(), self.job_id),
            )
            db.execute(
                "UPDATE preview_requests SET status='stale' WHERE job_id=?",
                (self.job_id,),
            )
        with self.assertRaises(HTTPException) as no_preview:
            main.request_job_render(self.job_id)
        self.assertEqual(no_preview.exception.status_code, 409)

    def test_queue_claim_prepare_and_finalize_require_current_approval(self):
        queued = main.request_job_render(self.job_id)["render"]
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(queued["job_id"], self.job_id)

        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        self.assertEqual(claimed["status"], "rendering")
        self.assertEqual(claimed["plan"]["target_duration_seconds"], 60)
        self.assertEqual(claimed["staged_path"], f"jobs/{self.job_id}/gameplay.mp4")

        progress = main.update_render_progress(
            claimed["id"],
            main.WorkerRenderProgressRequest(
                worker_id=self.worker_id, progress=65, message="Rendered approved cuts"
            ),
        )
        self.assertEqual(progress["progress"], 65)

        manifest = {
            "output_file": f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}/export-v01-720x1280.mp4",
            "size_bytes": 4096,
            "sha256": "b" * 64,
            "duration_seconds": 48.0,
            "width": 720,
            "height": 1280,
            "codec": "h264",
            "platforms": ["tiktok", "youtube_shorts"],
        }
        prepared = main.prepare_render_output(
            claimed["id"],
            main.WorkerRenderPreparedRequest(worker_id=self.worker_id, manifest=manifest),
        )
        self.assertEqual(prepared["status"], "publishing")

        main.PREVIEW_ROOT.mkdir(parents=True, exist_ok=True)
        music_preview_dir = main.PREVIEW_ROOT / "music"
        music_preview_dir.mkdir(parents=True, exist_ok=True)
        source_preview_ids = [f"{index:032x}" for index in (1, 2, 3)]
        for preview_id in source_preview_ids:
            (main.PREVIEW_ROOT / f"{preview_id}.mp4").write_bytes(b"temporary gameplay preview")
        music_preview = music_preview_dir / "track-preview.mp3"
        music_preview.write_bytes(b"persistent music preview")

        completed = main.finalize_render_output(
            claimed["id"], main.WorkerRenderFinalizeRequest(worker_id=self.worker_id)
        )["render"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["output_manifest"]["sha256"], "b" * 64)
        self.assertEqual(completed["progress"], 100)
        for preview_id in source_preview_ids:
            self.assertFalse((main.PREVIEW_ROOT / f"{preview_id}.mp4").exists())
        self.assertTrue(music_preview.is_file())
        with main.connect_db() as db:
            preview_statuses = [
                row["status"] for row in db.execute(
                    "SELECT status FROM preview_requests WHERE job_id=?",
                    (self.job_id,),
                )
            ]
        self.assertEqual(preview_statuses, ["stale", "stale", "stale"])

    def test_startup_cleanup_removes_orphaned_gameplay_previews_but_keeps_ready_and_music(self):
        main.PREVIEW_ROOT.mkdir(parents=True, exist_ok=True)
        music_preview_dir = main.PREVIEW_ROOT / "music"
        music_preview_dir.mkdir(parents=True, exist_ok=True)

        ready_id = f"{1:032x}"
        stale_id = f"{2:032x}"
        orphan_id = f"{9:032x}"
        ready_path = main.PREVIEW_ROOT / f"{ready_id}.mp4"
        stale_path = main.PREVIEW_ROOT / f"{stale_id}.mp4"
        orphan_path = main.PREVIEW_ROOT / f"{orphan_id}.mp4"
        music_preview = music_preview_dir / "track-preview.mp3"

        ready_path.write_bytes(b"ready review clip")
        stale_path.write_bytes(b"expired review clip")
        orphan_path.write_bytes(b"orphaned review clip")
        music_preview.write_bytes(b"persistent music preview")

        with main.connect_db() as db:
            db.execute(
                "UPDATE preview_requests SET status='stale' WHERE id=?",
                (stale_id,),
            )

        main.cleanup_orphaned_source_preview_files()

        self.assertTrue(ready_path.is_file())
        self.assertFalse(stale_path.exists())
        self.assertFalse(orphan_path.exists())
        self.assertTrue(music_preview.is_file())

    def test_completed_render_requires_explicit_force_to_queue_again(self):
        queued = main.request_job_render(self.job_id)["render"]
        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        manifest = {
            "output_file": f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}/export-v01-720x1280.mp4",
            "size_bytes": 4096,
            "sha256": "b" * 64,
            "duration_seconds": 48.0,
            "width": 720,
            "height": 1280,
            "codec": "h264",
            "platforms": ["tiktok", "youtube_shorts"],
        }
        main.prepare_render_output(
            claimed["id"],
            main.WorkerRenderPreparedRequest(worker_id=self.worker_id, manifest=manifest),
        )
        main.finalize_render_output(
            claimed["id"], main.WorkerRenderFinalizeRequest(worker_id=self.worker_id)
        )

        with main.connect_db() as db:
            expired_previews = db.execute(
                "SELECT COUNT(*) FROM preview_requests WHERE job_id=? AND status='stale'",
                (self.job_id,),
            ).fetchone()[0]
            ready_previews = db.execute(
                "SELECT COUNT(*) FROM preview_requests WHERE job_id=? AND status='ready'",
                (self.job_id,),
            ).fetchone()[0]
        self.assertEqual(expired_previews, 3)
        self.assertEqual(ready_previews, 0)

        unchanged = main.request_job_render(self.job_id)["render"]
        self.assertEqual(unchanged["status"], "completed")

        rerendered = main.request_job_render(self.job_id, force=True)["render"]
        self.assertNotEqual(rerendered["id"], queued["id"])
        self.assertEqual(rerendered["status"], "queued")
        self.assertIsNone(rerendered["output_manifest"])
        self.assertIn(
            self.job_id,
            [job["id"] for job in main.dashboard_data()["recent_jobs"]],
        )
        self.assertEqual(rerendered["progress"], 0)
        with main.connect_db() as db:
            previous = db.execute(
                "SELECT status, output_manifest_json FROM render_requests WHERE id=?",
                (queued["id"],),
            ).fetchone()
        self.assertEqual(previous["status"], "completed")
        self.assertIsNotNone(previous["output_manifest_json"])
        self.assertEqual(main.list_archive()["total"], 1)

        second_claim = main.claim_next_render(
            main.WorkerRenderClaimRequest(worker_id=self.worker_id)
        )
        self.assertEqual(second_claim["id"], rerendered["id"])
        self.assertEqual(second_claim["export_version"], 2)
        second_manifest = {
            "output_file": (
                f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}"
                "/export-v02-720x1280.mp4"
            ),
            "size_bytes": 4096,
            "sha256": "c" * 64,
            "duration_seconds": 48.0,
            "width": 720,
            "height": 1280,
            "codec": "h264",
            "platforms": ["tiktok", "youtube_shorts"],
        }
        main.prepare_render_output(
            second_claim["id"],
            main.WorkerRenderPreparedRequest(worker_id=self.worker_id, manifest=second_manifest),
        )
        main.finalize_render_output(
            second_claim["id"],
            main.WorkerRenderFinalizeRequest(worker_id=self.worker_id),
        )
        archive = main.list_archive()
        self.assertEqual(archive["total"], 2)
        self.assertEqual(
            {item["output_file"] for item in archive["items"]},
            {
                f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}/export-v01-720x1280.mp4",
                f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}/export-v02-720x1280.mp4",
            },
        )

    def test_legacy_render_unique_constraint_migrates_without_losing_exports(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        now = main.utc_now()
        with sqlite3.connect(legacy_path) as db:
            db.execute(
                """
                CREATE TABLE render_requests (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    plan_updated_at TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    claimed_by TEXT,
                    lease_expires_at TEXT,
                    progress REAL NOT NULL DEFAULT 0,
                    message TEXT NOT NULL,
                    output_manifest_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    UNIQUE(job_id, plan_updated_at)
                )
                """
            )
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json, status,
                    message, output_manifest_json, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, '{}', 'completed', 'Saved', '{}', ?, ?, ?)
                """,
                ("r" * 32, "j" * 24, now, now, now, now, now),
            )

        main.DB_PATH = legacy_path
        main.initialize_database()
        with main.connect_db() as db:
            preserved = db.execute(
                "SELECT status, output_manifest_json, export_version FROM render_requests WHERE id=?",
                ("r" * 32,),
            ).fetchone()
            unique_indexes = []
            for index in db.execute("PRAGMA index_list(render_requests)").fetchall():
                if index["unique"]:
                    columns = [
                        item["name"]
                        for item in db.execute(f"PRAGMA index_info('{index['name']}')").fetchall()
                    ]
                    unique_indexes.append(columns)
        self.assertEqual(preserved["status"], "completed")
        self.assertEqual(preserved["output_manifest_json"], "{}")
        self.assertIsNone(preserved["export_version"])
        self.assertNotIn(["job_id", "plan_updated_at"], unique_indexes)

    def test_export_directory_name_is_readable_stable_and_source_specific(self):
        first = main.export_directory_name("matches/My Gameplay.mp4", 2048, 123456789)
        same = main.export_directory_name("matches/My Gameplay.mp4", 2048, 123456789)
        changed = main.export_directory_name("matches/My Gameplay.mp4", 2048, 123456790)
        self.assertTrue(first.startswith("My-Gameplay-"))
        self.assertEqual(first, same)
        self.assertNotEqual(first, changed)
        self.assertNotIn("/", first)
        self.assertNotIn("\\", first)

    def test_reprocess_creates_a_fresh_job_and_preserves_original_recording(self):
        original = main.list_jobs(limit=10)["jobs"][0]
        result = main.reprocess_job(self.job_id)
        self.assertTrue(result["created"])
        self.assertNotEqual(result["job"]["id"], self.job_id)
        self.assertEqual(result["job"]["source_path"], original["source_path"])
        self.assertEqual(result["job"]["source_size"], original["source_size"])
        self.assertEqual(result["job"]["source_mtime_ns"], original["source_mtime_ns"])
        self.assertEqual(result["job"]["status"], "queued")
        jobs = main.list_jobs(limit=10)["jobs"]
        self.assertEqual({job["id"] for job in jobs}, {self.job_id, result["job"]["id"]})

    def test_force_does_not_reset_an_active_render(self):
        queued = main.request_job_render(self.job_id)["render"]
        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        self.assertEqual(claimed["id"], queued["id"])

        unchanged = main.request_job_render(self.job_id, force=True)["render"]
        self.assertEqual(unchanged["id"], queued["id"])
        self.assertEqual(unchanged["status"], "rendering")

    def test_repeated_approval_keeps_original_approval_timestamp(self):
        with main.connect_db() as db:
            before = db.execute(
                "SELECT creative_plan_approved_at FROM jobs WHERE id=?", (self.job_id,)
            ).fetchone()["creative_plan_approved_at"]
        main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=["H001", "H002", "H003"],
            ),
        )
        with main.connect_db() as db:
            after = db.execute(
                "SELECT creative_plan_approved_at FROM jobs WHERE id=?", (self.job_id,)
            ).fetchone()["creative_plan_approved_at"]
        self.assertEqual(after, before)

    def test_render_claim_is_staled_when_approval_or_plan_changes(self):
        queued = main.request_job_render(self.job_id)["render"]
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET creative_plan_approval='rejected', creative_plan_approved_at=NULL WHERE id=?",
                (self.job_id,),
            )
        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        self.assertIsNone(claimed)
        with main.connect_db() as db:
            status = db.execute(
                "SELECT status FROM render_requests WHERE id=?", (queued["id"],)
            ).fetchone()["status"]
        self.assertEqual(status, "stale")

    def test_worker_cannot_prepare_output_outside_render_directory(self):
        queued = main.request_job_render(self.job_id)["render"]
        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        bad_manifest = {
            "output_file": f"../outside/{queued['id']}.mp4",
            "size_bytes": 4096,
            "sha256": "b" * 64,
            "duration_seconds": 48.0,
            "width": 720,
            "height": 1280,
            "codec": "h264",
            "platforms": ["tiktok", "youtube_shorts"],
        }
        with self.assertRaises(HTTPException) as raised:
            main.prepare_render_output(
                claimed["id"],
                main.WorkerRenderPreparedRequest(worker_id=self.worker_id, manifest=bad_manifest),
            )
        self.assertEqual(raised.exception.status_code, 422)

    def test_prepared_output_is_rejected_if_plan_is_regenerated_before_finalization(self):
        queued = main.request_job_render(self.job_id)["render"]
        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        manifest = {
            "output_file": f"{main.export_directory_name('mlbb/gameplay.mp4', 2048, 123456789)}/export-v01-720x1280.mp4",
            "size_bytes": 4096,
            "sha256": "b" * 64,
            "duration_seconds": 48.0,
            "width": 720,
            "height": 1280,
            "codec": "h264",
            "platforms": ["tiktok", "youtube_shorts"],
        }
        main.prepare_render_output(
            claimed["id"],
            main.WorkerRenderPreparedRequest(worker_id=self.worker_id, manifest=manifest),
        )
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET creative_plan_updated_at=? WHERE id=?",
                (main.utc_now(), self.job_id),
            )
        with self.assertRaises(HTTPException) as raised:
            main.finalize_render_output(
                queued["id"], main.WorkerRenderFinalizeRequest(worker_id=self.worker_id)
            )
        self.assertEqual(raised.exception.status_code, 409)
        with main.connect_db() as db:
            status = db.execute(
                "SELECT status FROM render_requests WHERE id=?", (queued["id"],)
            ).fetchone()["status"]
        self.assertEqual(status, "stale")


if __name__ == "__main__":
    unittest.main()
