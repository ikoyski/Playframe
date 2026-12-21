import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from savage_worker import renderer


class WorkerRendererTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.scratch = Path(self.temp_dir.name) / "scratch"
        self.job_id = "a" * 24
        self.render_id = "b" * 32
        self.source = self.scratch / "jobs" / self.job_id / "gameplay.mp4"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"verified local recording bytes" * 20)
        self.payload = {
            "id": self.render_id,
            "job_id": self.job_id,
            "staged_path": f"jobs/{self.job_id}/gameplay.mp4",
            "source_size": self.source.stat().st_size,
            "source_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
            "plan": {
                "target_duration_seconds": 60,
                "output_resolution": "720x1280",
                "target_platforms": ["tiktok", "youtube_shorts"],
                "plan_title": "Savage to the Finish",
                "closing_card": "GG — FULL RUN IN BIO",
                "clips": [
                    {"candidate_id": "H001", "source_start_seconds": 100, "source_end_seconds": 118, "caption_overlay": "SAVAGE?", "visual_effect": "punch", "transition_effect": "cut"},
                    {"candidate_id": "H002", "source_start_seconds": 208, "source_end_seconds": 226, "caption_overlay": "KEEP THE PRESSURE", "visual_effect": "clean", "transition_effect": "crossfade"},
                    {"candidate_id": "H003", "source_start_seconds": 310, "source_end_seconds": 322, "caption_overlay": "HAS SLAIN", "visual_effect": "cinematic", "transition_effect": "flash"},
                ],
            },
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def fake_ffmpeg(self, command, **kwargs):
        output = Path(command[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"fake playable mp4 data" * 100)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    def fake_ffprobe(self, command, **kwargs):
        payload = {
            "format": {"duration": "47.5"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 720, "height": 1280, "duration": "47.5"},
                {"codec_type": "audio", "codec_name": "aac", "duration": "47.5"}
            ],
        }
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

    def test_payload_validator_rejects_traversal_and_runtime_violations(self):
        unsafe = dict(self.payload, staged_path=f"jobs/{self.job_id}/../../outside.mp4")
        with self.assertRaisesRegex(renderer.RenderError, "unsafe staged render path"):
            renderer.validate_render_payload(unsafe)

        too_long = json.loads(json.dumps(self.payload))
        too_long["plan"]["clips"][0]["source_end_seconds"] = 130
        with self.assertRaisesRegex(renderer.RenderError, "between 4 and 18"):
            renderer.validate_render_payload(too_long)

    def test_payload_rejects_unapproved_effect_values(self):
        unsafe = json.loads(json.dumps(self.payload))
        unsafe["plan"]["clips"][0]["visual_effect"] = "arbitrary_crop"
        with self.assertRaisesRegex(renderer.RenderError, "unsupported visual effect"):
            renderer.validate_render_payload(unsafe)

    def test_source_must_still_match_verified_staging_checksum(self):
        resolved = renderer.resolve_verified_source(self.payload, self.scratch)
        self.assertEqual(resolved, self.source)

        self.source.write_bytes(b"changed source" + b" " * (len(self.source.read_bytes()) - len(b"changed source")))
        with self.assertRaisesRegex(renderer.RenderError, "checksum"):
            renderer.resolve_verified_source(self.payload, self.scratch)

    def test_join_graph_connects_normalized_video_and_audio_streams(self):
        clips = json.loads(json.dumps(self.payload["plan"]["clips"]))
        # The transition effect on each clip describes the transition into it.
        clips[1]["transition_effect"] = "cut"
        graph, video_label, audio_label, duration = renderer._build_join_graph(
            clips,
            [18.0, 18.0, 12.0],
            has_audio=True,
        )

        self.assertIn("[1:v]setpts=PTS-STARTPTS,fps=30,format=yuv420p,settb=AVTB[v1]", graph)
        self.assertIn("[2:v]setpts=PTS-STARTPTS,fps=30,format=yuv420p,settb=AVTB[v2]", graph)
        self.assertIn("[v0][v1]concat=n=2:v=1:a=0[vx1]", graph)
        self.assertIn("[vx1][v2]xfade=", graph)
        self.assertIn("[1:a]asetpts=PTS-STARTPTS[a1]", graph)
        self.assertIn("[2:a]asetpts=PTS-STARTPTS[a2]", graph)
        self.assertIn("[a0][a1]concat=n=2:v=0:a=1[ax1]", graph)
        self.assertIn("[ax1][a2]acrossfade=", graph)
        self.assertEqual(video_label, "vx2")
        self.assertEqual(audio_label, "ax2")
        self.assertGreater(duration, 0)

    def test_builds_verified_vertical_h264_export_with_blurred_fit_background(self):
        progress = []
        def report(percent, message):
            progress.append((percent, message))

        def fake_run(command, **kwargs):
            if Path(command[0]).name == "ffprobe":
                if "-select_streams" in command:
                    return subprocess.CompletedProcess(command, 0, stdout="1\n", stderr="")
                return self.fake_ffprobe(command, **kwargs)
            return self.fake_ffmpeg(command, **kwargs)

        with patch.object(renderer.subprocess, "run", side_effect=fake_run) as run:
            result = renderer.build_render_file(
                self.payload,
                self.scratch,
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
                progress=report,
            )

        self.assertTrue(result["path"].is_file())
        self.assertEqual(result["width"], 720)
        self.assertEqual(result["height"], 1280)
        self.assertEqual(result["duration_seconds"], 47.5)
        self.assertEqual(result["audio_codec"], "aac")
        self.assertEqual(result["codec"], "h264")
        self.assertEqual(result["platforms"], ["tiktok", "youtube_shorts"])
        self.assertEqual(len(result["sha256"]), 64)
        ffmpeg_calls = [
            call.args[0] for call in run.call_args_list
            if Path(call.args[0][0]).name == "ffmpeg"
        ]
        self.assertEqual(len(ffmpeg_calls), 4)
        self.assertTrue(all("boxblur=18:2" in " ".join(command) for command in ffmpeg_calls[:3]))
        self.assertTrue(all("force_original_aspect_ratio=decrease" in " ".join(command) for command in ffmpeg_calls[:3]))
        self.assertTrue(all("libx264" in command for command in ffmpeg_calls[:3]))
        self.assertTrue(any("xfade=transition=fade" in " ".join(command) for command in ffmpeg_calls))
        self.assertTrue(any("acrossfade" in " ".join(command) for command in ffmpeg_calls))
        self.assertTrue(any("textfile=" in " ".join(command) for command in ffmpeg_calls[:3]))
        self.assertTrue(any("loudnorm=I=-16" in " ".join(command) for command in ffmpeg_calls[:3]))
        self.assertTrue(progress)

    def _render_with_probe_stream_durations(self, video_duration, audio_duration):
        def fake_run(command, **kwargs):
            if Path(command[0]).name == "ffprobe":
                if "-select_streams" in command:
                    return subprocess.CompletedProcess(command, 0, stdout="1\n", stderr="")
                data = json.loads(self.fake_ffprobe(command, **kwargs).stdout)
                data["streams"][0]["duration"] = str(video_duration)
                data["streams"][1]["duration"] = str(audio_duration)
                return subprocess.CompletedProcess(
                    command, 0, stdout=json.dumps(data), stderr=""
                )
            return self.fake_ffmpeg(command, **kwargs)

        with patch.object(renderer.subprocess, "run", side_effect=fake_run):
            return renderer.build_render_file(self.payload, self.scratch)

    def test_rejects_export_when_video_stream_is_short_even_if_container_is_long(self):
        with self.assertRaisesRegex(renderer.RenderError, "video stream duration"):
            self._render_with_probe_stream_durations("33.4", "47.5")

    def test_rejects_export_when_audio_stream_is_short_even_if_container_is_long(self):
        with self.assertRaisesRegex(renderer.RenderError, "audio stream duration"):
            self._render_with_probe_stream_durations("47.5", "33.4")

    def test_worker_does_not_claim_render_without_shared_output_mount(self):
        from savage_worker import agent

        worker = agent.Worker.__new__(agent.Worker)
        worker.output_dir = self.scratch / "output"
        worker.output_dir.mkdir()
        calls = []
        worker.request = lambda *args, **kwargs: calls.append((args, kwargs))

        with patch.object(agent.os.path, "ismount", return_value=False):
            worker.process_one_render()

        self.assertEqual(calls, [])

    def test_nvenc_failure_falls_back_to_cpu_encoder(self):
        seen = []
        def fake_run(command, **kwargs):
            if Path(command[0]).name == "ffprobe":
                if "-select_streams" in command:
                    return subprocess.CompletedProcess(command, 0, stdout="1\n", stderr="")
                return self.fake_ffprobe(command, **kwargs)
            seen.append(command)
            if "h264_nvenc" in command:
                raise subprocess.CalledProcessError(1, command, stderr="NVENC unavailable")
            return self.fake_ffmpeg(command, **kwargs)

        with patch.object(renderer.subprocess, "run", side_effect=fake_run):
            result = renderer.build_render_file(
                self.payload, self.scratch, prefer_nvenc=True
            )

        self.assertTrue(result["path"].is_file())
        self.assertTrue(any("h264_nvenc" in command for command in seen))
        self.assertTrue(any("libx264" in command for command in seen))


if __name__ == "__main__":
    unittest.main()
