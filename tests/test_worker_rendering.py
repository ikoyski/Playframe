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

from playframe_worker import renderer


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

    def write_licensed_sidecar(self, track):
        sidecar = Path(str(track) + ".json")
        sidecar.write_text(json.dumps({
            "schema_version": 1,
            "title": track.stem,
            "artist": "Test Artist",
            "rights": {
                "verified": True,
                "license_name": "Royalty-free test license",
                "rights_holder": "Example Rights Holder",
                "license_url": "https://example.com/license",
                "attribution": "Music by Example Rights Holder",
                "allowed_platforms": ["tiktok", "youtube_shorts"],
                "commercial_use": True,
            },
        }), encoding="utf-8")
        return sidecar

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


    def test_music_selection_rejects_path_traversal(self):
        unsafe = json.loads(json.dumps(self.payload))
        unsafe["plan"]["music_selection"] = {
            "enabled": True,
            "segments": [{
                "track_id": "c" * 32,
                "relative_path": "../outside.mp3",
                "file_size": 1024,
                "mtime_ns": 1,
                "rights_verified": True,
                "license_name": "Royalty-free test license",
                "start_seconds": 0,
                "end_seconds": 48,
                "source_offset_seconds": 0,
                "volume": 0.16,
            }],
        }
        with self.assertRaisesRegex(renderer.RenderError, "unsafe relative path"):
            renderer.validate_render_payload(unsafe)

    def test_selected_music_must_match_catalogued_file_identity(self):
        music_dir = self.scratch / "music"
        music_dir.mkdir()
        track = music_dir / "track-a.mp3"
        track.write_bytes(b"music bytes")
        self.write_licensed_sidecar(track)
        stat = track.stat()
        selection = {
            "enabled": True,
            "segments": [{
                "track_id": "c" * 32,
                "relative_path": "track-a.mp3",
                "file_size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "rights_verified": True,
                "license_name": "Royalty-free test license",
                "rights_holder": "Example Rights Holder",
                "license_url": "https://example.com/license",
                "attribution": "Music by Example Rights Holder",
                "allowed_platforms": ["tiktok", "youtube_shorts"],
                "start_seconds": 0,
                "end_seconds": 24,
                "source_offset_seconds": 0,
                "volume": 0.16,
            }],
        }
        resolved = renderer.resolve_music_segments(
            selection, music_dir, required_platforms=["tiktok", "youtube_shorts"]
        )
        self.assertEqual(resolved[0][0], track.resolve())

        track.write_bytes(b"changed music file")
        with self.assertRaisesRegex(renderer.RenderError, "changed after the catalog"):
            renderer.resolve_music_segments(selection, music_dir)

    def test_music_resolver_rejects_changed_or_platform_ineligible_sidecar(self):
        music_dir = self.scratch / "music-sidecar"
        music_dir.mkdir()
        track = music_dir / "track-a.mp3"
        track.write_bytes(b"music bytes")
        self.write_licensed_sidecar(track)
        stat = track.stat()
        segment = {
            "track_id": "c" * 32,
            "relative_path": track.name,
            "file_size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "rights_verified": True,
            "license_name": "Royalty-free test license",
            "rights_holder": "Example Rights Holder",
            "license_url": "https://example.com/license",
            "attribution": "Music by Example Rights Holder",
            "allowed_platforms": ["tiktok", "youtube_shorts"],
            "start_seconds": 0,
            "end_seconds": 24,
            "source_offset_seconds": 0,
            "volume": 0.16,
        }
        selection = {"enabled": True, "segments": [segment]}
        self.assertEqual(
            len(renderer.resolve_music_segments(
                selection, music_dir, required_platforms=["tiktok", "youtube_shorts"]
            )),
            1,
        )

        # The catalog snapshot still says eligible, but the current sidecar no longer does.
        changed = json.loads(Path(str(track) + ".json").read_text(encoding="utf-8"))
        changed["rights"]["verified"] = False
        Path(str(track) + ".json").write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(renderer.RenderError, "sidecar is missing, changed, or no longer eligible"):
            renderer.resolve_music_segments(
                selection, music_dir, required_platforms=["tiktok", "youtube_shorts"]
            )

    def test_builds_export_with_three_timed_music_sections_and_game_audio_ducking(self):
        music_dir = self.scratch / "music"
        music_dir.mkdir()
        segments = []
        for index, start, end in ((1, 0.0, 16.0), (2, 16.0, 32.0), (3, 32.0, 48.0)):
            track = music_dir / f"track-{index}.mp3"
            track.write_bytes(f"music track {index}".encode("utf-8") * 100)
            self.write_licensed_sidecar(track)
            stat = track.stat()
            segments.append({
                "track_id": str(index) * 32,
                "relative_path": track.name,
                "file_size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "title": f"Track {index}",
                "license_name": "Royalty-free test license",
                "rights_holder": "Example Rights Holder",
                "license_url": "https://example.com/license",
                "attribution": "Music by Example Rights Holder",
                "allowed_platforms": ["tiktok", "youtube_shorts"],
                "rights_verified": True,
                "start_seconds": start,
                "end_seconds": end,
                "source_offset_seconds": 0,
                "volume": 0.16,
                "fade_in_seconds": 0.8,
                "fade_out_seconds": 1.0,
            })
        payload = json.loads(json.dumps(self.payload))
        payload["plan"]["music_selection"] = {
            "enabled": True,
            "selection_method": "autonomous_mood_match_v1",
            "duck_game_audio": True,
            "segments": segments,
        }

        def fake_run(command, **kwargs):
            if Path(command[0]).name == "ffprobe":
                if "-select_streams" in command:
                    return subprocess.CompletedProcess(command, 0, stdout="1\n", stderr="")
                return self.fake_ffprobe(command, **kwargs)
            return self.fake_ffmpeg(command, **kwargs)

        with patch.object(renderer.subprocess, "run", side_effect=fake_run) as run:
            result = renderer.build_render_file(
                payload,
                self.scratch,
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
                music_dir=music_dir,
            )

        self.assertTrue(result["path"].is_file())
        self.assertEqual(result["audio_codec"], "aac")
        ffmpeg_commands = [
            call.args[0] for call in run.call_args_list
            if Path(call.args[0][0]).name == "ffmpeg"
        ]
        music_mix = next(
            command for command in ffmpeg_commands
            if "sidechaincompress=threshold=0.025" in " ".join(command)
        )
        self.assertIn("track-1.mp3", " ".join(music_mix))
        self.assertIn("track-2.mp3", " ".join(music_mix))
        self.assertIn("track-3.mp3", " ".join(music_mix))
        self.assertIn("adelay=16000|16000", " ".join(music_mix))
        self.assertIn("alimiter=limit=0.95", " ".join(music_mix))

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
        from playframe_worker import agent

        worker = agent.Worker.__new__(agent.Worker)
        worker.output_dir = self.scratch / "output"
        worker.output_dir.mkdir()
        calls = []
        worker.request = lambda *args, **kwargs: calls.append((args, kwargs))

        with patch.object(agent.os.path, "ismount", return_value=False):
            worker.process_one_render()

        self.assertEqual(calls, [])

    def test_worker_publishes_readable_versioned_export_and_cleans_temp_files(self):
        from playframe_worker import agent

        output_dir = self.scratch / "shared-output"
        output_dir.mkdir()
        render_id = self.render_id
        output_folder = "Screenrecording-20261221-abcdef12"
        local_work = self.scratch / "renders" / render_id
        local_work.mkdir(parents=True)
        (local_work / "temporary-cut.mp4").write_bytes(b"temporary")
        rendered_path = self.scratch / "rendered-source-name.mp4"
        rendered_path.write_bytes(b"verified rendered video bytes" * 100)
        digest = hashlib.sha256(rendered_path.read_bytes()).hexdigest()
        render_payload = {
            "id": render_id,
            "job_id": self.job_id,
            "source_path": "Screenrecording_20261221.com.mobile.legends.mp4",
            "source_size": 4096,
            "source_sha256": "c" * 64,
            "output_folder_name": output_folder,
            "export_version": 2,
        }
        captured_manifests = []

        class FakeResponse:
            def __init__(self, body=None):
                self.body = body or {}

            def json(self):
                return self.body

        def fake_request(method, endpoint, **kwargs):
            if endpoint == "/api/renders/claim":
                return FakeResponse({"render": render_payload})
            if endpoint.endswith("/prepared"):
                captured_manifests.append(kwargs["json"]["manifest"])
            return FakeResponse()

        worker = agent.Worker.__new__(agent.Worker)
        worker.output_dir = output_dir
        worker.scratch_dir = self.scratch
        worker.music_dir = self.scratch / "music"
        worker.worker_id = "test-render-worker"
        worker.request = fake_request
        worker.capabilities = lambda: {"nvenc_available": False}

        rendered = {
            "path": rendered_path,
            "size_bytes": rendered_path.stat().st_size,
            "sha256": digest,
            "duration_seconds": 47.5,
            "width": 720,
            "height": 1280,
            "codec": "h264",
            "platforms": ["tiktok", "youtube_shorts"],
            "resolution": "720x1280",
        }
        with patch.object(agent.os.path, "ismount", return_value=True), patch.object(
            agent, "build_render_file", return_value=rendered
        ):
            worker.process_one_render()

        final_file = output_dir / output_folder / "export-v02-720x1280.mp4"
        self.assertTrue(final_file.is_file())
        self.assertEqual(final_file.read_bytes(), rendered_path.read_bytes())
        self.assertEqual(
            captured_manifests[0]["output_file"],
            f"{output_folder}/export-v02-720x1280.mp4",
        )
        self.assertFalse((output_dir / ".playframe-staging" / render_id).exists())
        self.assertFalse((output_dir / ".playframe-staging").exists())
        self.assertFalse(local_work.exists())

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
