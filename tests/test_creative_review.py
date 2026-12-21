import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


class CreativeReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.original_db_path = main.DB_PATH
        self.original_preview_root = main.PREVIEW_ROOT
        main.DB_PATH = self.root / "savageeditor.db"
        main.PREVIEW_ROOT = self.root / "previews"
        main.initialize_database()
        self.worker_id = "review-worker"
        main.worker_heartbeat(
            main.WorkerHeartbeat(
                worker_id=self.worker_id,
                name="Review Worker",
                hostname="review-host",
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
        self.mark_job_analyzed()
        self.save_plan()

    def tearDown(self):
        main.DB_PATH = self.original_db_path
        main.PREVIEW_ROOT = self.original_preview_root
        self.temp_dir.cleanup()

    def mark_job_analyzed(self):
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
                analysis_report={
                    "schema_version": 1,
                    "candidates": [
                        {
                            "candidate_id": "H001",
                            "start_seconds": 100.0,
                            "end_seconds": 130.0,
                            "confidence": 0.9,
                            "evidence_types": ["mlbb_ocr", "audio_peak"],
                        },
                        {
                            "candidate_id": "H002",
                            "start_seconds": 200.0,
                            "end_seconds": 230.0,
                            "confidence": 0.8,
                            "evidence_types": ["mlbb_ocr"],
                        },
                        {
                            "candidate_id": "H003",
                            "start_seconds": 300.0,
                            "end_seconds": 330.0,
                            "confidence": 0.7,
                            "evidence_types": ["audio_peak"],
                        },
                    ],
                },
            ),
        )

    def save_plan(self):
        now = main.utc_now()
        record = {
            "schema_version": 1,
            "generated_at": now,
            "model": "test/model",
            "usage": {"total_tokens": 100},
            "plan": {
                "plan_title": "Test highlight",
                "target_duration_seconds": 60,
                "total_source_duration_seconds": 48.0,
                "clips": [
                    {
                        "candidate_id": "H001",
                        "order": 1,
                        "caption_overlay": "FIRST BLOOD",
                        "source_start_seconds": 108.0,
                        "source_end_seconds": 124.0,
                        "duration_seconds": 16.0,
                    },
                    {
                        "candidate_id": "H002",
                        "order": 2,
                        "source_start_seconds": 208.0,
                        "source_end_seconds": 224.0,
                        "duration_seconds": 16.0,
                    },
                    {
                        "candidate_id": "H003",
                        "order": 3,
                        "source_start_seconds": 308.0,
                        "source_end_seconds": 324.0,
                        "duration_seconds": 16.0,
                    },
                ],
                "approval_required": True,
                "rendering_enabled": False,
            },
        }
        with main.connect_db() as db:
            db.execute(
                """
                UPDATE jobs
                   SET creative_plan_json=?, creative_plan_updated_at=?,
                       creative_plan_approval='pending', creative_plan_reviewed_json='[]',
                       creative_plan_approved_at=NULL
                 WHERE id=?
                """,
                (json.dumps(record), now, self.job_id),
            )

    def request_preview(self, candidate_id="H001"):
        return main.request_job_clip_preview(
            self.job_id,
            main.PreviewRequestPayload(candidate_id=candidate_id),
        )["preview"]

    def make_preview_ready(self, preview):
        claimed = main.claim_next_preview(
            main.WorkerPreviewClaimRequest(worker_id=self.worker_id)
        )
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], preview["id"])
        fake_mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00"
        result = main.save_preview_bytes(preview["id"], self.worker_id, fake_mp4)
        self.assertEqual(result["status"], "ready")

    def make_all_previews_ready(self):
        previews = []
        for candidate_id in ["H001", "H002", "H003"]:
            preview = self.request_preview(candidate_id)
            self.make_preview_ready(preview)
            previews.append(preview)
        return previews

    def test_preview_request_uses_exact_plan_cut_bounds(self):
        preview = self.request_preview()
        self.assertEqual(preview["status"], "queued")
        self.assertEqual(preview["source_start_seconds"], 108.0)
        self.assertEqual(preview["source_end_seconds"], 124.0)

        repeated = self.request_preview()
        self.assertEqual(repeated["id"], preview["id"])

    def test_legacy_plan_must_be_regenerated_before_preview(self):
        with main.connect_db() as db:
            row = db.execute(
                "SELECT creative_plan_json FROM jobs WHERE id=?", (self.job_id,)
            ).fetchone()
            record = json.loads(row["creative_plan_json"])
            record["plan"].pop("target_duration_seconds")
            record["plan"]["clips"][0]["source_end_seconds"] = 132.0
            db.execute(
                "UPDATE jobs SET creative_plan_json=? WHERE id=?",
                (json.dumps(record), self.job_id),
            )

        with self.assertRaises(HTTPException) as outdated:
            self.request_preview("H001")
        self.assertEqual(outdated.exception.status_code, 409)
        self.assertIn("regenerate", outdated.exception.detail)
        with self.assertRaises(HTTPException) as outdated_approval:
            main.update_job_creative_plan_approval(
                self.job_id,
                main.CreativePlanApprovalRequest(
                    decision="approved",
                    reviewed_candidate_ids=["H001", "H002", "H003"],
                ),
            )
        self.assertEqual(outdated_approval.exception.status_code, 409)

    def test_worker_claims_and_completes_preview(self):
        preview = self.request_preview()
        claimed = main.claim_next_preview(
            main.WorkerPreviewClaimRequest(worker_id=self.worker_id)
        )
        self.assertEqual(claimed["status"], "building")
        self.assertEqual(claimed["staged_path"], f"jobs/{self.job_id}/gameplay.mp4")
        self.assertEqual(claimed["source_size"], 2048)

        fake_mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00"
        result = main.save_preview_bytes(preview["id"], self.worker_id, fake_mp4)
        self.assertEqual(result["status"], "ready")
        self.assertTrue((main.PREVIEW_ROOT / f"{preview['id']}.mp4").is_file())
        self.assertEqual(main.get_preview_status(preview["id"])["preview"]["status"], "ready")
        self.assertEqual(main.get_preview_file(preview["id"]).media_type, "video/mp4")

    def test_preview_upload_requires_current_worker_lease_and_mp4(self):
        preview = self.request_preview()
        fake_mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00"
        with self.assertRaises(HTTPException) as unclaimed:
            main.save_preview_bytes(preview["id"], self.worker_id, fake_mp4)
        self.assertEqual(unclaimed.exception.status_code, 409)

        main.claim_next_preview(main.WorkerPreviewClaimRequest(worker_id=self.worker_id))
        with self.assertRaises(HTTPException) as invalid:
            main.save_preview_bytes(preview["id"], self.worker_id, b"not an mp4 payload")
        self.assertEqual(invalid.exception.status_code, 422)

    def test_approval_requires_all_previews_and_explicit_review_acknowledgements(self):
        all_ids = ["H001", "H002", "H003"]
        with self.assertRaises(HTTPException) as no_preview:
            main.update_job_creative_plan_approval(
                self.job_id,
                main.CreativePlanApprovalRequest(
                    decision="approved",
                    reviewed_candidate_ids=all_ids,
                ),
            )
        self.assertEqual(no_preview.exception.status_code, 409)

        self.make_all_previews_ready()

        with self.assertRaises(HTTPException) as no_acknowledgement:
            main.update_job_creative_plan_approval(
                self.job_id,
                main.CreativePlanApprovalRequest(
                    decision="approved",
                    reviewed_candidate_ids=[],
                ),
            )
        self.assertEqual(no_acknowledgement.exception.status_code, 422)

        result = main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=all_ids,
            ),
        )
        self.assertEqual(result["job"]["creative_plan_approval"], "approved")
        self.assertEqual(result["job"]["creative_plan_reviewed_candidate_ids"], all_ids)
        self.assertIsNotNone(result["job"]["creative_plan_approved_at"])
        self.assertFalse(result["job"]["creative_plan"]["plan"]["rendering_enabled"])

    def test_rejecting_plan_does_not_require_preview(self):
        result = main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="rejected",
                reviewed_candidate_ids=["H001"],
            ),
        )
        self.assertEqual(result["job"]["creative_plan_approval"], "rejected")
        self.assertEqual(result["job"]["creative_plan_reviewed_candidate_ids"], ["H001"])
        self.assertIsNone(result["job"]["creative_plan_approved_at"])
        with self.assertRaises(HTTPException) as reapproval:
            main.update_job_creative_plan_approval(
                self.job_id,
                main.CreativePlanApprovalRequest(
                    decision="approved",
                    reviewed_candidate_ids=["H001", "H002", "H003"],
                ),
            )
        self.assertEqual(reapproval.exception.status_code, 409)

    def test_dashboard_only_exposes_renders_for_the_current_plan_version(self):
        with main.connect_db() as db:
            old_plan = db.execute(
                "SELECT creative_plan_updated_at FROM jobs WHERE id=?", (self.job_id,)
            ).fetchone()["creative_plan_updated_at"]
            current_plan = main.utc_now()
            old_render_time = main.utc_now()
            current_render_time = main.utc_now()
            db.execute(
                "UPDATE jobs SET creative_plan_updated_at=? WHERE id=?",
                (current_plan, self.job_id),
            )
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json,
                    status, progress, message, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'completed', 100, 'Old export', ?, ?, ?)
                """,
                (
                    "a" * 32, self.job_id, old_plan, main.utc_now(), "{}",
                    old_render_time,
                    old_render_time,
                    old_render_time,
                ),
            )
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json,
                    status, progress, message, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'completed', 100, 'Current export', ?, ?, ?)
                """,
                (
                    "b" * 32, self.job_id, current_plan, main.utc_now(), "{}",
                    current_render_time,
                    current_render_time,
                    current_render_time,
                ),
            )

        dashboard = main.dashboard_data()
        job = next(item for item in dashboard["recent_jobs"] if item["id"] == self.job_id)
        self.assertEqual([item["id"] for item in job["renders"]], ["b" * 32])
        self.assertEqual(job["renders"][0]["plan_updated_at"], current_plan)

    def test_regenerating_plan_resets_approval_and_stales_old_previews(self):
        previews = self.make_all_previews_ready()
        main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=["H001", "H002", "H003"],
            ),
        )

        regenerated = {
            "schema_version": 1,
            "generated_at": main.utc_now(),
            "model": "test/model",
            "usage": {},
            "plan": {
                "plan_title": "Revised plan",
                "clips": [{"candidate_id": "H001"}],
                "approval_required": True,
                "rendering_enabled": False,
            },
        }
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
            with patch("app.main.generate_edit_plan", return_value=regenerated):
                result = main.create_job_creative_plan(self.job_id)

        self.assertEqual(result["job"]["creative_plan_approval"], "pending")
        self.assertEqual(result["job"]["creative_plan_reviewed_candidate_ids"], [])
        with main.connect_db() as db:
            statuses = {
                row["id"]: row["status"]
                for row in db.execute(
                    "SELECT id, status FROM preview_requests WHERE job_id=?", (self.job_id,)
                ).fetchall()
            }
        for preview in previews:
            self.assertEqual(statuses[preview["id"]], "stale")
            self.assertFalse((main.PREVIEW_ROOT / f"{preview['id']}.mp4").exists())


    def test_caption_edit_preserves_source_reviews_and_previews_but_resets_approval(self):
        previews = self.make_all_previews_ready()
        candidate_ids = ["H001", "H002", "H003"]
        approved = main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=candidate_ids,
            ),
        )
        self.assertEqual(approved["job"]["creative_plan_approval"], "approved")
        old_version = approved["job"]["creative_plan_updated_at"]

        edited = main.update_job_creative_plan_captions(
            self.job_id,
            main.CreativePlanCaptionsUpdate(
                expected_plan_updated_at=old_version,
                captions=[main.CreativePlanCaptionUpdate(
                    candidate_id="H001",
                    caption_overlay="",
                )],
            ),
        )["job"]

        self.assertEqual(edited["creative_plan_approval"], "pending")
        self.assertIsNone(edited["creative_plan_approved_at"])
        self.assertEqual(edited["creative_plan_reviewed_candidate_ids"], candidate_ids)
        self.assertNotEqual(edited["creative_plan_updated_at"], old_version)
        self.assertEqual(edited["creative_plan"]["plan"]["clips"][0]["caption_overlay"], "")
        self.assertTrue(edited["creative_plan"].get("edited_at"))

        with main.connect_db() as db:
            current_previews = db.execute(
                "SELECT id, candidate_id, status, plan_updated_at FROM preview_requests WHERE job_id=?",
                (self.job_id,),
            ).fetchall()
        self.assertEqual({row["id"] for row in current_previews}, {item["id"] for item in previews})
        self.assertTrue(all(row["status"] == "ready" for row in current_previews))
        self.assertTrue(all(row["plan_updated_at"] == edited["creative_plan_updated_at"] for row in current_previews))

        reapproved = main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=candidate_ids,
            ),
        )
        self.assertEqual(reapproved["job"]["creative_plan_approval"], "approved")

    def test_caption_edit_rejects_stale_plan_version(self):
        with self.assertRaises(HTTPException) as raised:
            main.update_job_creative_plan_captions(
                self.job_id,
                main.CreativePlanCaptionsUpdate(
                    expected_plan_updated_at="stale-plan-version",
                    captions=[main.CreativePlanCaptionUpdate(
                        candidate_id="H001",
                        caption_overlay="Updated caption",
                    )],
                ),
            )
        self.assertEqual(raised.exception.status_code, 409)

    def test_regenerate_highlights_reuses_verified_stage_and_preserves_completed_export(self):
        previews = self.make_all_previews_ready()
        candidate_ids = ["H001", "H002", "H003"]
        approved = main.update_job_creative_plan_approval(
            self.job_id,
            main.CreativePlanApprovalRequest(
                decision="approved",
                reviewed_candidate_ids=candidate_ids,
            ),
        )["job"]
        old_plan_version = approved["creative_plan_updated_at"]
        now = main.utc_now()
        with main.connect_db() as db:
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json,
                    status, progress, message, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'completed', 100, 'Verified export', ?, ?, ?)
                """,
                (
                    "d" * 32, self.job_id, old_plan_version,
                    approved["creative_plan_approved_at"],
                    json.dumps(approved["creative_plan"]),
                    now, now, now,
                ),
            )

        queued = main.regenerate_job_highlights(self.job_id)
        job = queued["job"]
        self.assertTrue(queued["analysis_queued"])
        self.assertEqual(job["status"], "staged")
        self.assertEqual(job["progress"], 100)
        self.assertEqual(job["claimed_by"], self.worker_id)
        self.assertEqual(job["staged_path"], f"jobs/{self.job_id}/gameplay.mp4")
        self.assertEqual(job["source_sha256"], "a" * 64)
        self.assertIsNone(job["analysis_report"])
        self.assertIsNone(job["creative_plan"])
        self.assertEqual(job["creative_plan_approval"], "pending")
        self.assertEqual(job["creative_plan_reviewed_candidate_ids"], [])

        with main.connect_db() as db:
            preview_rows = db.execute(
                "SELECT id, status FROM preview_requests WHERE job_id=?",
                (self.job_id,),
            ).fetchall()
            completed = db.execute(
                "SELECT status FROM render_requests WHERE id=?",
                ("d" * 32,),
            ).fetchone()
        self.assertTrue(all(row["status"] == "stale" for row in preview_rows))
        self.assertEqual(completed["status"], "completed")
        for preview in previews:
            self.assertFalse((main.PREVIEW_ROOT / f"{preview['id']}.mp4").exists())

        claimed = main.claim_next_job(self.worker_id)
        self.assertEqual(claimed["id"], self.job_id)
        self.assertEqual(claimed["status"], "analyzing")

    def test_regenerate_highlights_refuses_while_render_is_active(self):
        now = main.utc_now()
        with main.connect_db() as db:
            version = db.execute(
                "SELECT creative_plan_updated_at FROM jobs WHERE id=?",
                (self.job_id,),
            ).fetchone()["creative_plan_updated_at"]
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, plan_json,
                    status, progress, message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', 0, 'Queued', ?, ?)
                """,
                ("e" * 32, self.job_id, version, now, "{}", now, now),
            )
        with self.assertRaises(HTTPException) as raised:
            main.regenerate_job_highlights(self.job_id)
        self.assertEqual(raised.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
