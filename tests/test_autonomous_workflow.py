import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


def generated_plan(*_args, **_kwargs):
    return {
        "schema_version": main.PLAN_SCHEMA_VERSION,
        "generated_at": "2026-12-21T00:00:00+00:00",
        "model": "test/autonomous",
        "usage": {"total_tokens": 10},
        "plan": {
            "plan_title": "Autonomous MLBB highlights",
            "creative_direction": "High-energy gameplay sequence with a clean opening.",
            "target_duration_seconds": 60,
            "target_platforms": ["tiktok", "youtube_shorts"],
            "output_resolution": "720x1280",
            "total_source_duration_seconds": 48.0,
            "clips": [
                {
                    "candidate_id": "H001", "order": 1,
                    "source_start_seconds": 1.0, "source_end_seconds": 17.0,
                    "duration_seconds": 16.0, "clip_title": "Opening fight",
                    "hook": "The fight starts fast", "rationale": "Strong opening evidence",
                    "pacing": "Fast", "caption_overlay": "FIRST FIGHT",
                    "sound_design": "Preserve game sound", "transition": "Cut",
                    "transition_effect": "cut", "visual_effect": "punch",
                },
                {
                    "candidate_id": "H002", "order": 2,
                    "source_start_seconds": 31.0, "source_end_seconds": 47.0,
                    "duration_seconds": 16.0, "clip_title": "Team fight",
                    "hook": "The pressure builds", "rationale": "Corroborated combat evidence",
                    "pacing": "Driving", "caption_overlay": "TEAM FIGHT",
                    "sound_design": "Preserve game sound", "transition": "Crossfade",
                    "transition_effect": "crossfade", "visual_effect": "clean",
                },
                {
                    "candidate_id": "H003", "order": 3,
                    "source_start_seconds": 61.0, "source_end_seconds": 77.0,
                    "duration_seconds": 16.0, "clip_title": "Final push",
                    "hook": "The final push", "rationale": "Strong ending evidence",
                    "pacing": "Sustained", "caption_overlay": "FINAL PUSH",
                    "sound_design": "Preserve game sound", "transition": "Cut",
                    "transition_effect": "cut", "visual_effect": "cinematic",
                },
            ],
            "closing_card": "",
            "post_caption": "A fast MLBB gameplay sequence.",
            "hashtags": ["#MLBB", "#Gameplay"],
            "review_notes": [],
            "approval_required": True,
            "rendering_enabled": False,
        },
    }


class AutonomousWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = main.DB_PATH
        self.original_preview = main.PREVIEW_ROOT
        self.original_rendering_enabled = main.RENDERING_ENABLED
        main.DB_PATH = Path(self.temp_dir.name) / "playframe.db"
        main.PREVIEW_ROOT = Path(self.temp_dir.name) / "previews"
        main.RENDERING_ENABLED = False
        main.initialize_database()
        main.update_settings(main.SettingsUpdate(production_mode="autonomous"))
        self.worker_id = "autonomous-worker"
        main.worker_heartbeat(main.WorkerHeartbeat(
            worker_id=self.worker_id,
            name="Autonomous Worker",
            hostname="autonomous-host",
            capabilities={},
            scan_count=1,
        ))
        registered = main.register_job(main.JobRegistration(
            source_path="mlbb/autonomous-test.mp4",
            size_bytes=4096,
            modified_ns=987654321,
            game_profile="auto",
        ))
        self.job_id = registered["job"]["id"]
        self._mark_job_analyzed()
        self._add_music_tracks(3)

    def tearDown(self):
        main.DB_PATH = self.original_db
        main.PREVIEW_ROOT = self.original_preview
        main.RENDERING_ENABLED = self.original_rendering_enabled
        self.temp_dir.cleanup()

    def _mark_job_analyzed(self):
        main.claim_next_job(self.worker_id)
        main.update_job_progress(self.job_id, main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="staged",
            progress=100,
            message="Source staged and verified",
            staged_path=f"jobs/{self.job_id}/autonomous-test.mp4",
            source_sha256="a" * 64,
        ))
        main.claim_next_job(self.worker_id)
        report = {
            "schema_version": 1,
            "game_profile_resolved": "mobile_legends",
            "media": {"duration_seconds": 100, "video": {"width": 1080, "height": 1920}},
            "candidate_count": 3,
            "candidates": [
                {"candidate_id": "H001", "start_seconds": 0, "end_seconds": 20,
                 "peak_seconds": 9, "confidence": 0.95, "evidence_types": ["mlbb_ocr"],
                 "pov_assessment": {"status": "evaluated", "classification": "direct_combat",
                    "verdict": "qualified", "score": 91, "confidence": 0.92}},
                {"candidate_id": "H002", "start_seconds": 30, "end_seconds": 50,
                 "peak_seconds": 39, "confidence": 0.91, "evidence_types": ["audio_peak"],
                 "pov_assessment": {"status": "evaluated", "classification": "relevant_setup",
                    "verdict": "qualified", "score": 82, "confidence": 0.88}},
                {"candidate_id": "H003", "start_seconds": 60, "end_seconds": 80,
                 "peak_seconds": 69, "confidence": 0.90, "evidence_types": ["scene_change"],
                 "pov_assessment": {"status": "evaluated", "classification": "direct_combat",
                    "verdict": "qualified", "score": 87, "confidence": 0.90}},
            ],
        }
        main.update_job_progress(self.job_id, main.JobProgressUpdate(
            worker_id=self.worker_id,
            status="analyzed",
            progress=100,
            message="Gameplay analysis complete",
            analysis_report=report,
        ))

    def _add_music_tracks(self, count):
        with main.connect_db() as db:
            for index in range(count):
                relative_path = f"track-{index + 1}.mp3"
                track_id = hashlib.sha256(relative_path.casefold().encode()).hexdigest()[:32]
                metadata = {
                    "title": f"Track {index + 1}",
                    "artist": "ElevenLabs sample library",
                    "mood": [["energetic"], ["retro"], ["intense"]][index],
                    "license_name": "Royalty-free pre-generated sample",
                    "license_url": "https://elevenlabs.io/music/video-game",
                    "attribution": "ElevenLabs Video Game Music",
                    "allowed_platforms": ["tiktok", "youtube_shorts"],
                    "commercial_use": True,
                }
                db.execute(
                    """
                    INSERT INTO music_tracks(
                        track_id, worker_id, relative_path, file_size, mtime_ns,
                        metadata_json, rights_verified, eligible, metadata_error,
                        preview_sha256, preview_ready, preview_error, active, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, NULL, ?, 1, NULL, 1, ?)
                    """,
                    (
                        track_id, self.worker_id, relative_path, 1024 + index, 1000 + index,
                        json.dumps(metadata), "b" * 64, main.utc_now(),
                    ),
                )

    def test_autonomous_plan_is_machine_approved_without_faking_human_review(self):
        with patch.object(main, "generate_edit_plan", side_effect=generated_plan):
            result = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
                worker_id=self.worker_id
            ))

        self.assertEqual(result["status"], "approved_waiting_render")
        with main.connect_db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            render_count = db.execute("SELECT COUNT(*) AS n FROM render_requests").fetchone()["n"]
        self.assertEqual(job["autonomous_status"], "approved_waiting_render")
        self.assertEqual(job["creative_plan_approval"], "pending")
        self.assertIsNone(job["creative_plan_approved_at"])
        self.assertEqual(json.loads(job["creative_plan_reviewed_json"]), [])
        self.assertIsNotNone(job["creative_plan_machine_approved_at"])
        decision = json.loads(job["creative_plan_machine_decision_json"])
        self.assertEqual(decision["decision_by"], "playframe-autonomous-policy-v1")
        self.assertTrue(decision["checks"]["human_review_bypassed"])
        self.assertTrue(decision["checks"]["evidence_quality_validated"])
        plan = json.loads(job["creative_plan_json"])["plan"]
        self.assertEqual(plan["approval_mode"], "autonomous_machine")
        self.assertFalse(plan["human_approval_required"])
        self.assertFalse(plan["approval_required"])
        self.assertEqual(plan["approval_status"], "machine_approved")
        self.assertEqual(len(plan["music_selection"]["segments"]), 3)
        self.assertEqual(render_count, 0)

    def test_render_lock_still_blocks_machine_approved_export_then_allows_queue_when_enabled(self):
        with patch.object(main, "generate_edit_plan", side_effect=generated_plan):
            first = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
                worker_id=self.worker_id
            ))
        self.assertEqual(first["status"], "approved_waiting_render")
        with self.assertRaises(HTTPException) as locked:
            main.request_job_render(self.job_id)
        self.assertEqual(locked.exception.status_code, 503)

        main.RENDERING_ENABLED = True
        queued = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
            worker_id=self.worker_id
        ))
        self.assertEqual(queued["status"], "render_queued")
        self.assertEqual(queued["render"]["approval_source"], "machine")
        claimed = main.claim_next_render(main.WorkerRenderClaimRequest(worker_id=self.worker_id))
        self.assertEqual(claimed["approval_source"], "machine")
        with main.connect_db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
        self.assertEqual(job["creative_plan_approval"], "pending")
        self.assertEqual(job["autonomous_status"], "rendering")

    def test_autonomous_workflow_rejects_unqualified_clip_even_if_director_returns_it(self):
        with main.connect_db() as db:
            job = db.execute("SELECT analysis_json FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            report = json.loads(job["analysis_json"])
            report["candidates"][0]["pov_assessment"]["verdict"] = "unverified"
            report["candidates"][0]["pov_assessment"]["score"] = 20
            db.execute(
                "UPDATE jobs SET analysis_json=? WHERE id=?",
                (json.dumps(report), self.job_id),
            )
            db.commit()

        with patch.object(main, "generate_edit_plan", side_effect=generated_plan):
            result = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
                worker_id=self.worker_id
            ))

        self.assertEqual(result["status"], "failed")
        self.assertIn("POV-qualified", result["error"])
        self.assertIn("H001", result["error"])

    def test_machine_approved_render_rechecks_pov_evidence(self):
        with patch.object(main, "generate_edit_plan", side_effect=generated_plan):
            result = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
                worker_id=self.worker_id
            ))
        self.assertEqual(result["status"], "approved_waiting_render")

        with main.connect_db() as db:
            job = db.execute("SELECT analysis_json FROM jobs WHERE id=?", (self.job_id,)).fetchone()
            report = json.loads(job["analysis_json"])
            report["candidates"][0]["pov_assessment"]["verdict"] = "unverified"
            report["candidates"][0]["pov_assessment"]["score"] = 20
            db.execute(
                "UPDATE jobs SET analysis_json=? WHERE id=?",
                (json.dumps(report), self.job_id),
            )
            db.commit()

        main.RENDERING_ENABLED = True
        with self.assertRaises(HTTPException) as blocked:
            main.request_job_render(self.job_id)
        self.assertEqual(blocked.exception.status_code, 409)
        self.assertIn("POV-qualified", blocked.exception.detail)

    def test_dashboard_failure_count_includes_autonomous_plan_failures(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE jobs SET autonomous_status='failed', autonomous_error=? WHERE id=?",
                ("Creative plan must contain between 3 and 6 clips", self.job_id),
            )

        dashboard = main.dashboard_data()

        self.assertEqual(dashboard["counts"]["autonomous_failed"], 1)
        self.assertEqual(dashboard["counts"]["failed"], 1)
        failed_job = next(job for job in dashboard["recent_jobs"] if job["id"] == self.job_id)
        self.assertEqual(
            failed_job["autonomous_error"],
            "Creative plan must contain between 3 and 6 clips",
        )

    def test_assisted_mode_never_runs_autonomous_planning(self):
        main.update_settings(main.SettingsUpdate(production_mode="assisted"))
        with patch.object(main, "generate_edit_plan", side_effect=AssertionError("must not call model")):
            result = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
                worker_id=self.worker_id
            ))
        self.assertEqual(result["status"], "disabled")
        with main.connect_db() as db:
            job = db.execute("SELECT autonomous_status FROM jobs WHERE id=?", (self.job_id,)).fetchone()
        self.assertEqual(job["autonomous_status"], "pending")

    def test_autonomous_mode_blocks_when_music_is_enabled_but_no_tracks_are_eligible(self):
        with main.connect_db() as db:
            db.execute("DELETE FROM music_tracks")
        with patch.object(main, "generate_edit_plan", side_effect=generated_plan):
            result = main.advance_autonomous_workflow(main.AutonomousAdvanceRequest(
                worker_id=self.worker_id
            ))
        self.assertEqual(result["status"], "failed")
        self.assertIn("no rights-eligible tracks", result["error"])
        with main.connect_db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (self.job_id,)).fetchone()
        self.assertEqual(job["autonomous_status"], "failed")
        self.assertIsNone(job["creative_plan_machine_approved_at"])



    def test_autonomous_all_game_profiles_allow_qualified_player_assists(self):
        for profile in ("mlbb", "codm", "world_war_z", "left_4_dead_2", "generic"):
            with self.subTest(profile=profile):
                analysis = {
                    "game_profile_resolved": profile,
                    "selection_policy": "pov_outcome_priority",
                    "candidates": [
                        {
                            "candidate_id": "H001",
                            "pov_assessment": {
                                "status": "evaluated", "verdict": "qualified",
                                "classification": "direct_combat", "score": 90, "confidence": 0.9,
                                "kill_verdict": "confirmed_player_kill",
                            },
                        },
                        {
                            "candidate_id": "H002",
                            "pov_assessment": {
                                "status": "evaluated", "verdict": "qualified",
                                "classification": "direct_combat", "score": 90, "confidence": 0.9,
                                "kill_verdict": "confirmed_player_assist",
                            },
                        },
                    ],
                }
                plan = {
                    "selection_policy": "pov_outcome_priority",
                    "outcome_priority_mode": "player_kills_first",
                    "clips": [{"candidate_id": "H002"}],
                }

                self.assertEqual(main._unqualified_pov_candidate_ids(plan, analysis), [])

    def test_autonomous_still_rejects_unrelated_global_event_candidates(self):
        analysis = {
            "game_profile_resolved": "world_war_z",
            "selection_policy": "pov_outcome_priority",
            "candidates": [{
                "candidate_id": "H001",
                "pov_assessment": {
                    "status": "evaluated", "verdict": "reject",
                    "classification": "unrelated_global_event", "score": 10, "confidence": 0.96,
                    "kill_verdict": "excluded",
                },
            }],
        }
        plan = {
            "selection_policy": "pov_outcome_priority",
            "outcome_priority_mode": "qualified_pov_highlights",
            "clips": [{"candidate_id": "H001"}],
        }

        self.assertEqual(main._unqualified_pov_candidate_ids(plan, analysis), ["H001"])


if __name__ == "__main__":
    unittest.main()
