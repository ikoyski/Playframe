from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, Callable

RENDER_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{24}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_RESOLUTIONS = {"1080x1920": (1080, 1920), "720x1280": (720, 1280)}
ALLOWED_PLATFORMS = {"tiktok", "youtube_shorts"}
MAX_RENDER_BYTES = 2 * 1024 * 1024 * 1024


class RenderError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_render_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate all render identifiers and creative decisions before touching media."""
    render_id = str(payload.get("id", ""))
    job_id = str(payload.get("job_id", ""))
    if not RENDER_ID_PATTERN.fullmatch(render_id):
        raise RenderError("Server returned an invalid render identifier")
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise RenderError("Server returned an invalid render job identifier")

    staged_text = str(payload.get("staged_path", "")).replace("\\", "/")
    staged = PurePosixPath(staged_text)
    if (
        staged.is_absolute()
        or len(staged.parts) < 3
        or staged.parts[0] != "jobs"
        or staged.parts[1] != job_id
        or any(part in ("", ".", "..") for part in staged.parts)
    ):
        raise RenderError("Server returned an unsafe staged render path")

    source_size = payload.get("source_size")
    if isinstance(source_size, bool) or not isinstance(source_size, int) or source_size <= 0:
        raise RenderError("Render source size is invalid")
    digest = str(payload.get("source_sha256", "")).lower()
    if not SHA256_PATTERN.fullmatch(digest):
        raise RenderError("Render source checksum is invalid")

    plan = payload.get("plan")
    if not isinstance(plan, dict):
        raise RenderError("Approved render plan is missing")
    target = plan.get("target_duration_seconds")
    if target not in {45, 60}:
        raise RenderError("Render plan has an unsupported target runtime")
    clips = plan.get("clips")
    if not isinstance(clips, list) or not 1 <= len(clips) <= 6:
        raise RenderError("Render plan must contain between one and six cuts")

    seen: set[str] = set()
    total = 0.0
    validated_clips: list[dict[str, Any]] = []
    for clip in clips:
        if not isinstance(clip, dict):
            raise RenderError("Render plan contains an invalid cut")
        candidate_id = str(clip.get("candidate_id", ""))
        if not candidate_id or len(candidate_id) > 24 or candidate_id in seen:
            raise RenderError("Render plan contains a missing or duplicate candidate")
        seen.add(candidate_id)
        try:
            start = float(clip["source_start_seconds"])
            end = float(clip["source_end_seconds"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RenderError("Render plan contains invalid source timecodes") from exc
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            raise RenderError("Render plan contains invalid source timecodes")
        duration = end - start
        if duration < 4 or duration > 18:
            raise RenderError("Every rendered cut must be between 4 and 18 seconds")
        total += duration
        validated_clips.append({
            "candidate_id": candidate_id,
            "start": start,
            "end": end,
            "duration": duration,
        })

    if total < target * 0.8 or total > target + 0.5:
        raise RenderError("Render plan does not satisfy the approved target runtime")

    resolution = str(plan.get("output_resolution", ""))
    if resolution not in ALLOWED_RESOLUTIONS:
        raise RenderError("Render plan has an unsupported output resolution")
    platforms = plan.get("target_platforms")
    if (
        not isinstance(platforms, list)
        or not platforms
        or len(platforms) != len(set(platforms))
        or not set(platforms).issubset(ALLOWED_PLATFORMS)
    ):
        raise RenderError("Render plan has invalid output targets")

    return {
        "id": render_id,
        "job_id": job_id,
        "staged_path": staged.as_posix(),
        "source_size": source_size,
        "source_sha256": digest,
        "plan": plan,
        "clips": validated_clips,
        "target_duration_seconds": target,
        "resolution": resolution,
        "platforms": list(platforms),
    }


def resolve_verified_source(
    payload: dict[str, Any],
    scratch_dir: Path,
) -> Path:
    validated = validate_render_payload(payload)
    scratch_root = scratch_dir.resolve(strict=True)
    relative = PurePosixPath(validated["staged_path"])
    source = scratch_root.joinpath(*relative.parts).resolve(strict=True)
    try:
        source.relative_to(scratch_root)
    except ValueError as exc:
        raise RenderError("Staged render source resolves outside worker scratch") from exc
    if not source.is_file() or source.stat().st_size != validated["source_size"]:
        raise RenderError("Staged render source is missing or its size changed")
    if sha256_file(source) != validated["source_sha256"]:
        raise RenderError("Staged render source checksum no longer matches the verified copy")
    return source


def _run(command: list[str], timeout: int = 900) -> None:
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "FFmpeg returned a non-zero exit status")[-1600:]
        raise RenderError(detail) from exc
    except subprocess.TimeoutExpired as exc:
        raise RenderError("FFmpeg render timed out") from exc


def _video_filter(width: int, height: int) -> str:
    # Keep the entire gameplay frame visible. A blurred, enlarged copy fills
    # the vertical canvas instead of cropping HUD elements off the sides.
    return (
        f"[0:v:0]split=2[background][foreground];"
        f"[background]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},boxblur=18:2[background_blur];"
        f"[foreground]scale={width}:{height}:force_original_aspect_ratio=decrease[fit];"
        f"[background_blur][fit]overlay=(W-w)/2:(H-h)/2,"
        f"fps=30,setsar=1,format=yuv420p[video]"
    )


def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def build_render_file(
    payload: dict[str, Any],
    scratch_dir: Path,
    *,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    prefer_nvenc: bool = False,
    progress: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """Render one approved plan into a deterministic 9:16 MP4 on local SSD."""
    validated = validate_render_payload(payload)
    source = resolve_verified_source(payload, scratch_dir)
    reporter = progress or (lambda _percent, _message: None)
    width, height = ALLOWED_RESOLUTIONS[validated["resolution"]]

    work_dir = scratch_dir / "renders" / validated["id"]
    if work_dir.exists():
        for item in sorted(work_dir.rglob("*"), reverse=True):
            if item.is_file() or item.is_symlink():
                item.unlink(missing_ok=True)
            elif item.is_dir():
                item.rmdir()
    work_dir.mkdir(parents=True, exist_ok=True)

    segment_paths: list[Path] = []
    filter_graph = _video_filter(width, height)
    for index, clip in enumerate(validated["clips"], start=1):
        output = work_dir / f"cut-{index:02d}.mp4"
        segment_paths.append(output)
        reporter(
            5 + int(65 * (index - 1) / len(validated["clips"])),
            f"Rendering approved cut {index} of {len(validated['clips'])}",
        )
        base = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source),
            "-ss", f"{clip['start']:.3f}",
            "-t", f"{clip['duration']:.3f}",
            "-filter_complex", filter_graph,
            "-map", "[video]",
            "-map", "0:a?",
            "-r", "30",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-video_track_timescale", "90000",
            "-avoid_negative_ts", "make_zero",
            "-f", "mp4",
            str(output),
        ]
        nvenc_command = base[:-1] + [
            "-c:v", "h264_nvenc", "-preset", "p5", "-cq", "22", "-b:v", "0",
            base[-1],
        ]
        cpu_command = base[:-1] + [
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            base[-1],
        ]
        if prefer_nvenc:
            try:
                _run(nvenc_command)
            except RenderError:
                output.unlink(missing_ok=True)
                _run(cpu_command)
        else:
            _run(cpu_command)
        if not output.is_file() or output.stat().st_size < 64:
            raise RenderError(f"FFmpeg did not produce a valid file for cut {index}")

    reporter(76, "Joining rendered cuts into the final vertical edit")
    concat_file = work_dir / "concat.txt"
    concat_file.write_text(
        "".join(f"file '{_escape_concat_path(path)}'\n" for path in segment_paths),
        encoding="utf-8",
    )
    output = work_dir / f"savageeditor-{validated['job_id']}-{validated['resolution']}.mp4"
    _run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-c", "copy", "-movflags", "+faststart",
        "-f", "mp4", str(output),
    ])
    if not output.is_file():
        raise RenderError("FFmpeg did not produce the final export")
    size_bytes = output.stat().st_size
    if size_bytes < 1024 or size_bytes > MAX_RENDER_BYTES:
        raise RenderError("Final export size is outside the permitted 1 KiB–2 GiB range")

    try:
        probe = subprocess.run(
            [
                ffprobe, "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
                "-of", "json", str(output),
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        probe_data = json.loads(probe.stdout or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise RenderError("FFprobe could not verify the final export") from exc

    streams = probe_data.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    duration = float(probe_data.get("format", {}).get("duration") or 0)
    if not video or video.get("codec_name") != "h264":
        raise RenderError("Final export does not contain an H.264 video stream")
    if int(video.get("width") or 0) != width or int(video.get("height") or 0) != height:
        raise RenderError("Final export dimensions do not match the approved resolution")
    expected_duration = sum(item["duration"] for item in validated["clips"])
    if duration <= 0 or abs(duration - expected_duration) > max(2.0, expected_duration * 0.04):
        raise RenderError("Final export duration does not match the approved edit plan")

    reporter(90, "Final export encoded and verified")
    return {
        "path": output,
        "size_bytes": size_bytes,
        "sha256": sha256_file(output),
        "duration_seconds": round(duration, 3),
        "width": width,
        "height": height,
        "platforms": validated["platforms"],
        "resolution": validated["resolution"],
        "codec": "h264",
    }
