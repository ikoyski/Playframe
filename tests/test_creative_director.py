import io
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
from app.creative_director import (
    CreativeDirectorError,
    build_evidence_payload,
    generate_edit_plan,
    prune_weak_audio_only_clips,
    _parse_json_object,
    validate_edit_plan,
)


def sample_report():
    return {
        "schema_version": 1,
        "game_profile_resolved": "mlbb",
        "selection_policy": "pov_relevant",
        "media": {
            "duration_seconds": 600,
            "video": {"width": 1920, "height": 1080},
        },
        "candidates": [
            {
                "candidate_id": "H001",
                "title": "MLBB Savage moment",
                "start_seconds": 100.0,
                "end_seconds": 130.0,
                "peak_seconds": 112.0,
                "confidence": 0.99,
                "evidence_types": ["mlbb_ocr", "audio_peak"],
                "ocr_events": [
                    {
                        "label": "SAVAGE",
                        "timestamp_seconds": 112.0,
                        "weight": 0.99,
                        "text": "PRIVATE RAW OCR STRING",
                    }
                ],
                "audio_peaks": [{"timestamp_seconds": 113.0, "confidence": 0.62}],
                "scene_changes": [110.5],
            },
            {
                "candidate_id": "H002",
                "title": "High-activity gameplay moment",
                "start_seconds": 250.0,
                "end_seconds": 280.0,
                "peak_seconds": 264.0,
                "confidence": 0.68,
                "evidence_types": ["audio_peak"],
                "ocr_events": [],
                "audio_peaks": [{"timestamp_seconds": 264.0, "confidence": 0.68}],
                "scene_changes": [],
            },
            {
                "candidate_id": "H003",
                "title": "MLBB Has Slain moment",
                "start_seconds": 320.0,
                "end_seconds": 350.0,
                "peak_seconds": 334.0,
                "confidence": 0.76,
                "evidence_types": ["mlbb_ocr"],
                "ocr_events": [{"label": "HAS SLAIN", "timestamp_seconds": 334.0, "weight": 0.76}],
                "audio_peaks": [],
                "scene_changes": [],
            },
        ],
    }


def pov_qualified_report():
    report = sample_report()
    for candidate in report["candidates"]:
        candidate["pov_assessment"] = {
            "status": "evaluated",
            "classification": "direct_combat",
            "verdict": "qualified",
            "score": 90,
            "confidence": 0.9,
            "rationale": "The player's hero visibly participates in combat.",
            "score_breakdown": {
                "player_action": 90, "enemy_interaction": 85, "visible_outcome": 80,
                "gameplay_context": 75, "continuity": 80,
            },
            "visible_evidence": ["Player hero attacks an enemy hero"],
        }
    return report


def sample_raw_plan():
    return {
        "plan_title": "Clutch to the Finish",
        "creative_direction": "Open on the strongest confirmed OCR signal, then build to a second high-energy beat.",
        "clips": [
            {
                "candidate_id": "H001",
                "order": 1,
                "clip_title": "The Final Push",
                "hook": "One fight. Everything changes.",
                "source_start_seconds": 104.0,
                "source_end_seconds": 122.0,
                "rationale": "The candidate has the strongest OCR and corroborating audio evidence.",
                "pacing": "Start immediately before the peak and keep the payoff readable.",
                "caption_overlay": "NO WAY!",
                "sound_design": "Retain game audio; use a subtle impact accent at the peak.",
                "transition": "Hard cut into the next beat.",
                "transition_effect": "cut",
                "visual_effect": "punch",
            },
            {
                "candidate_id": "H002",
                "order": 2,
                "clip_title": "Keep the Pressure",
                "hook": "The fight is not over.",
                "source_start_seconds": 256.0,
                "source_end_seconds": 274.0,
                "rationale": "A separate audio-activity moment provides a follow-up beat.",
                "pacing": "Use a tight build and avoid over-editing uncertain action.",
                "caption_overlay": "STAY IN THE FIGHT",
                "sound_design": "Keep original gameplay audio prominent.",
                "transition": "Short dip to the closing card.",
                "transition_effect": "dip_to_black",
                "visual_effect": "clean",
            },
            {
                "candidate_id": "H003",
                "order": 3,
                "clip_title": "Late Kill Feed",
                "hook": "Another fight turns.",
                "source_start_seconds": 328.0,
                "source_end_seconds": 340.0,
                "rationale": "A distinct MLBB OCR cue provides another narrative beat.",
                "pacing": "Keep the cue and immediate aftermath together.",
                "caption_overlay": "HAS SLAIN",
                "sound_design": "Preserve the original game audio.",
                "transition": "Cut to the closing card.",
                "transition_effect": "crossfade",
                "visual_effect": "cinematic",
            },
        ],
        "closing_card": "More moments from the match.",
        "post_caption": "A match full of close calls and big moments.",
        "hashtags": ["MobileLegends", "MLBB"],
        "review_notes": ["Confirm OCR timing against the source before rendering."],
    }


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


class CreativeDirectorValidationTests(unittest.TestCase):
    def test_provider_evidence_excludes_raw_ocr_text_and_media(self):
        evidence = build_evidence_payload(sample_report())
        encoded = json.dumps(evidence)

        self.assertIn("H001", encoded)
        self.assertIn("SAVAGE", encoded)
        self.assertNotIn("PRIVATE RAW OCR STRING", encoded)
        self.assertNotIn("video_bytes", encoded)
        self.assertEqual(evidence["candidate_count"], 3)

    def test_provider_evidence_excludes_pov_rejections_and_can_require_qualification(self):
        report = sample_report()
        report["candidates"][0]["pov_assessment"] = {
            "status": "evaluated",
            "classification": "unrelated_global_event",
            "verdict": "reject",
            "score": 5,
            "confidence": 0.94,
            "rationale": "A global kill announcement appears while the POV hero walks elsewhere.",
            "visible_evidence": ["Hero is traversing an empty lane"],
        }
        report["candidates"][1]["pov_assessment"] = {
            "status": "evaluated",
            "classification": "direct_combat",
            "verdict": "qualified",
            "score": 91,
            "confidence": 0.9,
            "rationale": "The POV hero visibly engages an enemy.",
            "score_breakdown": {
                "player_action": 90, "enemy_interaction": 85, "visible_outcome": 80,
                "gameplay_context": 75, "continuity": 80,
            },
            "visible_evidence": ["Hero uses an ability against an enemy"],
        }

        assisted = build_evidence_payload(report)
        autonomous = build_evidence_payload(report, require_pov=True)

        self.assertEqual([item["candidate_id"] for item in assisted["candidates"]], ["H002", "H003"])
        self.assertEqual([item["candidate_id"] for item in autonomous["candidates"]], ["H002"])
        self.assertEqual(autonomous["candidates"][0]["pov_assessment"]["verdict"], "qualified")
        self.assertEqual(
            autonomous["candidates"][0]["pov_assessment"]["score_breakdown"]["player_action"],
            90,
        )

    def test_autonomous_evidence_requires_at_least_one_pov_qualified_candidate(self):
        with self.assertRaisesRegex(CreativeDirectorError, "No POV-qualified candidates"):
            build_evidence_payload(sample_report(), require_pov=True)

    def test_plan_validation_rejects_pov_rejected_candidates(self):
        report = pov_qualified_report()
        report["candidates"][0]["pov_assessment"]["verdict"] = "reject"
        with self.assertRaisesRegex(CreativeDirectorError, "unknown candidate"):
            validate_edit_plan(
                sample_raw_plan(),
                report,
                ["tiktok"],
                "1080x1920",
                require_pov=True,
            )

    def test_plan_is_grounded_and_uses_persisted_delivery_settings(self):
        plan = validate_edit_plan(
            sample_raw_plan(),
            sample_report(),
            ["tiktok", "youtube_shorts"],
            "1080x1920",
        )

        self.assertEqual(plan["target_platforms"], ["tiktok", "youtube_shorts"])
        self.assertEqual(plan["output_resolution"], "1080x1920")
        self.assertEqual([clip["candidate_id"] for clip in plan["clips"]], ["H001", "H002", "H003"])
        self.assertEqual(plan["total_edit_duration_seconds"], 48.0)
        self.assertEqual(plan["total_source_duration_seconds"], 48.0)
        self.assertEqual(plan["source_recording_duration_seconds"], 600.0)
        self.assertEqual(plan["target_duration_seconds"], 60)
        self.assertTrue(plan["approval_required"])
        self.assertFalse(plan["rendering_enabled"])
        self.assertEqual(plan["hashtags"], ["#MobileLegends", "#MLBB"])

    def test_autonomous_plan_omits_weak_audio_only_filler_when_runtime_still_passes(self):
        plan = {
            "target_duration_seconds": 60,
            "total_edit_duration_seconds": 59.0,
            "total_source_duration_seconds": 59.0,
            "review_notes": [],
            "clips": [
                {"candidate_id": "H001", "order": 1, "duration_seconds": 13.0,
                 "candidate_confidence": 0.66, "evidence_types": ["mlbb_ocr", "audio_peak"]},
                {"candidate_id": "H003", "order": 2, "duration_seconds": 10.0,
                 "candidate_confidence": 0.70, "evidence_types": ["mlbb_ocr"]},
                {"candidate_id": "H007", "order": 3, "duration_seconds": 12.0,
                 "candidate_confidence": 0.68, "evidence_types": ["mlbb_ocr", "audio_peak"]},
                {"candidate_id": "H009", "order": 4, "duration_seconds": 10.0,
                 "candidate_confidence": 0.486, "evidence_types": ["audio_peak"]},
                {"candidate_id": "H010", "order": 5, "duration_seconds": 14.0,
                 "candidate_confidence": 0.602, "evidence_types": ["mlbb_ocr", "audio_peak", "scene_change"]},
            ],
        }

        result = prune_weak_audio_only_clips(plan)

        self.assertEqual(
            [clip["candidate_id"] for clip in result["clips"]],
            ["H001", "H003", "H007", "H010"],
        )
        self.assertEqual([clip["order"] for clip in result["clips"]], [1, 2, 3, 4])
        self.assertEqual(result["total_edit_duration_seconds"], 49.0)
        self.assertEqual(result["total_source_duration_seconds"], 49.0)
        self.assertEqual(
            result["quality_filter"]["excluded_low_confidence_audio_only_candidate_ids"],
            ["H009"],
        )
        self.assertIn("H009", result["review_notes"][-1])

    def test_autonomous_quality_filter_keeps_weak_audio_clip_if_removal_breaks_minimum_runtime(self):
        plan = {
            "target_duration_seconds": 60,
            "total_edit_duration_seconds": 50.0,
            "total_source_duration_seconds": 50.0,
            "review_notes": [],
            "clips": [
                {"candidate_id": "H001", "order": 1, "duration_seconds": 18.0,
                 "candidate_confidence": 0.90, "evidence_types": ["mlbb_ocr"]},
                {"candidate_id": "H002", "order": 2, "duration_seconds": 18.0,
                 "candidate_confidence": 0.88, "evidence_types": ["scene_change"]},
                {"candidate_id": "H003", "order": 3, "duration_seconds": 10.0,
                 "candidate_confidence": 0.49, "evidence_types": ["audio_peak"]},
                {"candidate_id": "H004", "order": 4, "duration_seconds": 4.0,
                 "candidate_confidence": 0.75, "evidence_types": ["mlbb_ocr"]},
            ],
        }

        result = prune_weak_audio_only_clips(plan)

        self.assertIn("H003", [clip["candidate_id"] for clip in result["clips"]])
        self.assertEqual(result["total_edit_duration_seconds"], 50.0)
        self.assertEqual(
            result["quality_filter"]["excluded_low_confidence_audio_only_candidate_ids"],
            [],
        )

    def test_autonomous_generation_marks_machine_validation_and_uses_mode_specific_prompt(self):
        response_payload = {
            "model": "openai/example-model",
            "choices": [{"message": {"content": json.dumps(sample_raw_plan())}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 10},
        }
        captured = {}

        def fake_opener(request, timeout):
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse(response_payload)

        result = generate_edit_plan(
            api_key="test-secret",
            model="openrouter/auto",
            analysis_report=pov_qualified_report(),
            settings={
                "production_mode": "autonomous",
                "output_profiles": ["tiktok"],
                "render_quality": "1080x1920",
                "target_duration": "60",
            },
            opener=fake_opener,
        )
        plan = result["plan"]
        system_prompt = captured["body"]["messages"][0]["content"]
        self.assertEqual(plan["approval_mode"], "autonomous_machine")
        self.assertFalse(plan["human_approval_required"])
        self.assertFalse(plan["approval_required"])
        self.assertEqual(plan["approval_status"], "pending_machine_validation")
        self.assertIn("fully autonomous production", system_prompt)
        self.assertNotIn("DRAFT for a human editor", system_prompt)
        self.assertEqual(plan["total_edit_duration_seconds"], 48.0)

    def test_empty_caption_overlay_is_allowed_to_suppress_the_caption(self):
        raw = sample_raw_plan()
        raw["clips"][0]["caption_overlay"] = ""
        plan = validate_edit_plan(
            raw,
            sample_report(),
            ["tiktok"],
            "1080x1920",
        )
        self.assertEqual(plan["clips"][0]["caption_overlay"], "")

    def test_plan_rejects_unsupported_visual_or_transition_effect(self):
        raw = sample_raw_plan()
        raw["clips"][0]["visual_effect"] = "crop_zoom"
        with self.assertRaisesRegex(CreativeDirectorError, "unsupported visual effect"):
            validate_edit_plan(raw, sample_report(), ["tiktok"], "1080x1920")

        raw = sample_raw_plan()
        raw["clips"][0]["transition_effect"] = "run_untrusted_filter"
        with self.assertRaisesRegex(CreativeDirectorError, "unsupported transition effect"):
            validate_edit_plan(raw, sample_report(), ["tiktok"], "1080x1920")

    def test_plan_respects_45_second_target_runtime(self):
        raw = sample_raw_plan()
        raw["clips"][2]["source_end_seconds"] = 334.0
        plan = validate_edit_plan(
            raw, sample_report(), ["tiktok"], "1080x1920", target_duration_seconds=45
        )
        self.assertEqual(plan["total_source_duration_seconds"], 42.0)
        self.assertEqual(plan["target_duration_seconds"], 45)

    def test_plan_rejects_total_runtime_above_target(self):
        with self.assertRaisesRegex(CreativeDirectorError, "Planned runtime"):
            validate_edit_plan(
                sample_raw_plan(), sample_report(), ["tiktok"], "1080x1920",
                target_duration_seconds=45,
            )

    def test_plan_rejects_individual_cut_longer_than_18_seconds(self):
        raw = sample_raw_plan()
        raw["clips"][0]["source_end_seconds"] = 123.0
        with self.assertRaisesRegex(CreativeDirectorError, "between 4 and 18 seconds"):
            validate_edit_plan(raw, sample_report(), ["tiktok"], "1080x1920")

    def test_plan_rejects_unsupported_target_runtime(self):
        with self.assertRaisesRegex(CreativeDirectorError, "Target edit duration"):
            validate_edit_plan(
                sample_raw_plan(), sample_report(), ["tiktok"], "1080x1920",
                target_duration_seconds=30,
            )

    def test_plan_rejects_unknown_candidate(self):
        raw = sample_raw_plan()
        raw["clips"][0]["candidate_id"] = "H999"

        with self.assertRaisesRegex(CreativeDirectorError, "unknown candidate"):
            validate_edit_plan(raw, sample_report(), ["tiktok"], "1080x1920")

    def test_plan_rejects_clip_outside_candidate_window(self):
        raw = sample_raw_plan()
        raw["clips"][0]["source_start_seconds"] = 99.0

        with self.assertRaisesRegex(CreativeDirectorError, "outside its detected candidate window"):
            validate_edit_plan(raw, sample_report(), ["tiktok"], "1080x1920")

    def test_plan_rejects_repeated_candidate(self):
        raw = sample_raw_plan()
        raw["clips"][1]["candidate_id"] = "H001"

        with self.assertRaisesRegex(CreativeDirectorError, "repeats candidate"):
            validate_edit_plan(raw, sample_report(), ["tiktok"], "1080x1920")

    def test_plan_requires_at_least_one_publish_target(self):
        with self.assertRaisesRegex(CreativeDirectorError, "Select at least one publishing target"):
            validate_edit_plan(sample_raw_plan(), sample_report(), [], "1080x1920")

    def test_json_parser_accepts_markdown_fences_and_leading_prose(self):
        content = "Plan draft follows:\n```json\n" + json.dumps(sample_raw_plan()) + "\n```"
        parsed = _parse_json_object(content, finish_reason="stop")
        self.assertEqual(parsed, sample_raw_plan())

    def test_json_parser_reports_token_truncation_separately(self):
        with self.assertRaisesRegex(CreativeDirectorError, "truncated.*token limit"):
            _parse_json_object('{"clips":[', finish_reason="length")

    def test_json_parser_rejects_non_object_json(self):
        with self.assertRaisesRegex(CreativeDirectorError, "not an object"):
            _parse_json_object('["not", "a", "plan"]', finish_reason="stop")

    def test_openrouter_request_uses_schema_and_returns_usage_metadata(self):
        response_payload = {
            "model": "openai/example-model",
            "choices": [{"message": {"content": json.dumps(sample_raw_plan())}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 900,
                "completion_tokens": 500,
                "total_tokens": 1400,
                "cost": 0.002,
            },
        }
        captured = {}

        def fake_opener(request, timeout):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse(response_payload)

        result = generate_edit_plan(
            api_key="test-secret",
            model="openrouter/auto",
            analysis_report=sample_report(),
            settings={
                "output_profiles": ["tiktok"],
                "render_quality": "720x1280",
            },
            opener=fake_opener,
        )

        self.assertEqual(captured["url"], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(captured["timeout"], 90)
        self.assertEqual(captured["body"]["response_format"]["type"], "json_schema")
        self.assertTrue(captured["body"]["response_format"]["json_schema"]["strict"])
        self.assertEqual(captured["body"]["provider"]["require_parameters"], True)
        self.assertEqual(captured["body"]["max_tokens"], 12000)
        self.assertEqual(
            captured["body"]["response_format"]["json_schema"]["schema"]["properties"]["clips"]["items"]["properties"]["rationale"]["maxLength"],
            240,
        )
        self.assertEqual(captured["body"]["response_format"]["json_schema"]["schema"]["properties"]["clips"]["minItems"], 3)
        self.assertEqual(captured["body"]["response_format"]["json_schema"]["schema"]["properties"]["clips"]["maxItems"], 3)
        self.assertEqual(captured["body"]["plugins"], [{"id": "response-healing"}])
        prompt = captured["body"]["messages"][1]["content"]
        self.assertNotIn("PRIVATE RAW OCR STRING", prompt)
        self.assertIn("witty, playful gaming-creator voice", captured["body"]["messages"][0]["content"])
        self.assertEqual(result["model"], "openai/example-model")
        self.assertEqual(result["usage"]["total_tokens"], 1400)
        self.assertEqual(result["usage"]["cost_usd"], 0.002)
        self.assertEqual(result["plan"]["target_platforms"], ["tiktok"])
        self.assertEqual(result["plan"]["output_resolution"], "720x1280")
        self.assertEqual(result["plan"]["approval_mode"], "human")
        self.assertTrue(result["plan"]["human_approval_required"])
        self.assertTrue(result["plan"]["approval_required"])
        self.assertEqual(result["plan"]["approval_status"], "pending_human_review")


    def test_openrouter_retries_once_when_clip_count_is_out_of_bounds(self):
        invalid_plan = sample_raw_plan()
        invalid_plan["clips"] = []
        payloads = [
            {
                "model": "deepseek/example-model",
                "choices": [{"message": {"content": json.dumps(invalid_plan)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "cost": 0.001},
            },
            {
                "model": "deepseek/example-model",
                "choices": [{"message": {"content": json.dumps(sample_raw_plan())}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 500, "total_tokens": 620, "cost": 0.002},
            },
        ]
        captured_messages = []

        def fake_opener(request, timeout):
            body = json.loads(request.data.decode("utf-8"))
            captured_messages.append(body["messages"])
            return FakeResponse(payloads.pop(0))

        result = generate_edit_plan(
            api_key="test-secret",
            model="deepseek/example-model",
            analysis_report=pov_qualified_report(),
            settings={"output_profiles": ["tiktok"], "production_mode": "autonomous"},
            opener=fake_opener,
        )

        self.assertEqual(len(captured_messages), 2)
        self.assertIn("Correct the previous JSON edit plan", captured_messages[1][-1]["content"])
        self.assertEqual(len(result["plan"]["clips"]), 3)
        self.assertEqual(result["usage"]["prompt_tokens"], 220)
        self.assertEqual(result["usage"]["completion_tokens"], 520)
        self.assertEqual(result["usage"]["total_tokens"], 740)
        self.assertEqual(result["usage"]["cost_usd"], 0.003)


    def test_openrouter_retries_once_when_total_runtime_is_out_of_bounds(self):
        short_plan = sample_raw_plan()
        short_plan["clips"][0]["source_start_seconds"] = 106.0
        short_plan["clips"][0]["source_end_seconds"] = 118.0
        short_plan["clips"][1]["source_start_seconds"] = 258.0
        short_plan["clips"][1]["source_end_seconds"] = 270.0
        short_plan["clips"][2]["source_start_seconds"] = 328.0
        short_plan["clips"][2]["source_end_seconds"] = 340.0

        payloads = [
            {
                "model": "deepseek/example-model",
                "choices": [{"message": {"content": json.dumps(short_plan)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 300, "total_tokens": 400, "cost": 0.001},
            },
            {
                "model": "deepseek/example-model",
                "choices": [{"message": {"content": json.dumps(sample_raw_plan())}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 140, "completion_tokens": 500, "total_tokens": 640, "cost": 0.002},
            },
        ]
        captured_messages = []

        def fake_opener(request, timeout):
            body = json.loads(request.data.decode("utf-8"))
            captured_messages.append(body["messages"])
            return FakeResponse(payloads.pop(0))

        result = generate_edit_plan(
            api_key="test-secret",
            model="deepseek/example-model",
            analysis_report=sample_report(),
            settings={"output_profiles": ["tiktok"], "target_duration": "60"},
            opener=fake_opener,
        )

        self.assertEqual(len(captured_messages), 2)
        correction = captured_messages[1][-1]["content"]
        self.assertIn("combined clip runtime failed validation", correction)
        self.assertIn("between 48 and 60 seconds", correction)
        self.assertIn("lengthen each selected cut", correction)
        self.assertEqual(result["plan"]["total_edit_duration_seconds"], 48.0)

    def test_openrouter_retries_once_and_shortens_overlong_runtime(self):
        long_plan = sample_raw_plan()
        corrected_plan = sample_raw_plan()
        corrected_plan["clips"][2]["source_start_seconds"] = 331.0

        payloads = [
            {
                "model": "deepseek/example-model",
                "choices": [{"message": {"content": json.dumps(long_plan)}, "finish_reason": "stop"}],
            },
            {
                "model": "deepseek/example-model",
                "choices": [{"message": {"content": json.dumps(corrected_plan)}, "finish_reason": "stop"}],
            },
        ]
        captured_messages = []

        def fake_opener(request, timeout):
            body = json.loads(request.data.decode("utf-8"))
            captured_messages.append(body["messages"])
            return FakeResponse(payloads.pop(0))

        result = generate_edit_plan(
            api_key="test-secret",
            model="deepseek/example-model",
            analysis_report=sample_report(),
            settings={"output_profiles": ["tiktok"], "target_duration": "45"},
            opener=fake_opener,
        )

        self.assertEqual(len(captured_messages), 2)
        correction = captured_messages[1][-1]["content"]
        self.assertIn("previous total was 48 seconds, which is too long", correction)
        self.assertIn("shortening selected cuts", correction)
        self.assertEqual(result["plan"]["total_edit_duration_seconds"], 45.0)

    def test_openrouter_retries_once_with_larger_budget_when_response_is_truncated(self):
        payloads = [
            {
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 2000, "completion_tokens": 12000, "total_tokens": 14000, "cost": 0.006},
            },
            {
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "choices": [{"message": {"content": json.dumps(sample_raw_plan())}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2100, "completion_tokens": 1800, "total_tokens": 3900, "cost": 0.002},
            },
        ]
        requests = []

        def fake_opener(request, timeout):
            body = json.loads(request.data.decode("utf-8"))
            requests.append(body)
            return FakeResponse(payloads.pop(0))

        result = generate_edit_plan(
            api_key="test-secret",
            model="deepseek/deepseek-v4.1-flash-1214",
            analysis_report=pov_qualified_report(),
            settings={"output_profiles": ["tiktok"], "production_mode": "autonomous"},
            opener=fake_opener,
        )

        self.assertEqual([item["max_tokens"] for item in requests], [12000, 18000])
        self.assertEqual(requests[0]["reasoning_effort"], "low")
        self.assertIn("completion-token limit", requests[1]["messages"][-1]["content"])
        self.assertEqual(len(result["plan"]["clips"]), 3)
        self.assertEqual(result["usage"]["prompt_tokens"], 4100)
        self.assertEqual(result["usage"]["completion_tokens"], 13800)
        self.assertEqual(result["usage"]["total_tokens"], 17900)
        self.assertEqual(result["usage"]["cost_usd"], 0.008)

    def test_openrouter_reports_a_second_truncation_clearly(self):
        payloads = [
            {
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            },
            {
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            },
        ]

        def fake_opener(request, timeout):
            return FakeResponse(payloads.pop(0))

        with self.assertRaisesRegex(CreativeDirectorError, "truncated.*larger 18000-token retry budget"):
            generate_edit_plan(
                api_key="test-secret",
                model="deepseek/deepseek-v4.1-flash-1214",
                analysis_report=pov_qualified_report(),
                settings={"output_profiles": ["tiktok"], "production_mode": "autonomous"},
                opener=fake_opener,
            )


class CreativeDirectorEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = main.DB_PATH
        main.DB_PATH = Path(self.temp_dir.name) / "playframe.db"
        main.initialize_database()
        self.worker_id = "creative-worker"
        main.worker_heartbeat(
            main.WorkerHeartbeat(
                worker_id=self.worker_id,
                name="Creative Worker",
                hostname="creative-host",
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
                analysis_report=sample_report(),
            ),
        )

    def test_endpoint_persists_plan_on_analyzed_job(self):
        self.mark_job_analyzed()
        saved_plan = {
            "schema_version": 1,
            "generated_at": "2026-12-21T00:00:00+00:00",
            "model": "openai/example-model",
            "usage": {"total_tokens": 100},
            "plan": {
                "schema_version": 1,
                "plan_title": "Approved for review",
                "clips": [{"candidate_id": "H001"}],
                "approval_required": True,
                "rendering_enabled": False,
            },
        }

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
            with patch("app.main.generate_edit_plan", return_value=saved_plan) as generate:
                result = main.create_job_creative_plan(self.job_id)

        generate.assert_called_once()
        self.assertEqual(result["job"]["creative_plan"], saved_plan)
        self.assertEqual(result["job"]["status"], "analyzed")
        self.assertIsNotNone(result["job"]["creative_plan_updated_at"])

    def test_endpoint_requires_analyzed_job(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
            with self.assertRaises(HTTPException) as raised:
                main.create_job_creative_plan(self.job_id)

        self.assertEqual(raised.exception.status_code, 409)

    def test_endpoint_requires_openrouter_key(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(HTTPException) as raised:
                main.create_job_creative_plan(self.job_id)

        self.assertEqual(raised.exception.status_code, 503)



    def outcome_priority_report(self, game_profile="generic"):
        report = pov_qualified_report()
        report["game_profile_resolved"] = game_profile
        report["selection_policy"] = "pov_outcome_priority"
        attributions = [
            ("player_kill", "confirmed_player_kill"),
            ("player_assist", "confirmed_player_assist"),
            ("teammate_kill", "excluded"),
        ]
        for candidate, (attribution, verdict) in zip(report["candidates"], attributions):
            candidate["pov_assessment"].update({
                "kill_attribution": attribution,
                "kill_verdict": verdict,
                "kill_confidence": 0.96,
                "kill_rationale": "Test evidence for " + attribution,
                "kill_evidence": ["Candidate-local visual evidence"],
            })
        return report

    def test_all_game_profiles_prioritize_player_kills_then_assists(self):
        for profile in ("mlbb", "codm", "world_war_z", "left_4_dead_2", "generic"):
            with self.subTest(profile=profile):
                evidence = build_evidence_payload(self.outcome_priority_report(profile))
                self.assertEqual(evidence["selection_policy"], "pov_outcome_priority")
                self.assertEqual(evidence["outcome_priority_mode"], "player_kills_first")
                self.assertEqual(
                    [item["candidate_id"] for item in evidence["candidates"]],
                    ["H001", "H002", "H003"],
                )
                self.assertEqual(
                    [item["selection_priority"] for item in evidence["candidates"]],
                    ["player_kill", "player_assist", "pov_highlight"],
                )

    def test_assists_are_next_priority_when_no_player_kill_is_confirmed(self):
        report = self.outcome_priority_report("world_war_z")
        report["candidates"][0]["pov_assessment"]["kill_verdict"] = "excluded"
        report["candidates"][0]["pov_assessment"]["kill_attribution"] = "player_combat_no_kill"

        evidence = build_evidence_payload(report)

        self.assertEqual(evidence["outcome_priority_mode"], "player_assists_first")
        self.assertEqual(
            [item["selection_priority"] for item in evidence["candidates"]],
            ["player_assist", "pov_highlight", "pov_highlight"],
        )
        self.assertEqual([item["candidate_id"] for item in evidence["candidates"]], ["H002", "H001", "H003"])

    def test_other_qualified_highlights_remain_available_without_confirmed_eliminations(self):
        report = self.outcome_priority_report("left_4_dead_2")
        for candidate in report["candidates"]:
            candidate["pov_assessment"]["kill_verdict"] = "excluded"
            candidate["pov_assessment"]["kill_attribution"] = "player_combat_no_kill"

        evidence = build_evidence_payload(report)

        self.assertEqual(evidence["outcome_priority_mode"], "qualified_pov_highlights")
        self.assertEqual(len(evidence["candidates"]), 3)
        self.assertTrue(all(item["selection_priority"] == "pov_highlight" for item in evidence["candidates"]))

    def test_plan_cannot_skip_player_kills_for_lower_priority_clips(self):
        report = self.outcome_priority_report("codm")
        raw = sample_raw_plan()
        raw["clips"] = raw["clips"][1:]
        raw["clips"][0]["order"] = 1
        raw["clips"][1]["order"] = 2

        with self.assertRaises(CreativeDirectorError) as raised:
            validate_edit_plan(
                raw,
                report,
                ["tiktok"],
                "1080x1920",
                target_duration_seconds=45,
                minimum_clip_count=2,
                maximum_clip_count=2,
            )

        self.assertIn("skipped higher-priority POV outcome evidence", str(raised.exception))

    def test_game_agnostic_priority_does_not_change_normal_runtime_requirement(self):
        report = self.outcome_priority_report("codm")
        raw = sample_raw_plan()

        plan = validate_edit_plan(
            raw,
            report,
            ["tiktok"],
            "1080x1920",
            target_duration_seconds=60,
            minimum_clip_count=3,
            maximum_clip_count=3,
        )

        self.assertEqual(plan["selection_policy"], "pov_outcome_priority")
        self.assertEqual(plan["outcome_priority_mode"], "player_kills_first")
        self.assertEqual(plan["total_edit_duration_seconds"], 48.0)
        self.assertTrue(main.creative_plan_matches_runtime_policy(plan, {"target_duration": "60"}))


if __name__ == "__main__":
    unittest.main()
