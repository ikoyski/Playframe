from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import textwrap
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .music_library import read_track_metadata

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



VISUAL_EFFECTS = {"clean", "punch", "cinematic"}
TRANSITION_EFFECTS = {"cut", "crossfade", "flash", "wipe", "dip_to_black"}
FONT_FILE = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
VISUAL_FILTERS = {
    "clean": "eq=contrast=1.035:saturation=1.05:brightness=0.003,unsharp=5:5:0.28:5:5:0.0",
    "punch": "eq=contrast=1.085:saturation=1.14:brightness=0.002,unsharp=5:5:0.42:5:5:0.0",
    "cinematic": "eq=contrast=1.08:saturation=0.96:brightness=-0.003,unsharp=5:5:0.32:5:5:0.0",
}
TRANSITION_PROFILES = {
    "cut": ("fade", 1 / 30), "crossfade": ("fade", 0.32),
    "flash": ("fadewhite", 0.18), "wipe": ("wipeleft", 0.28),
    "dip_to_black": ("fadeblack", 0.28),
}


def _normalise_transition_effect(clip: dict[str, Any]) -> str:
    explicit = clip.get("transition_effect")
    if explicit is not None:
        value = str(explicit).strip().lower()
        if value not in TRANSITION_EFFECTS:
            raise RenderError("Render plan contains an unsupported transition effect")
        return value
    label = str(clip.get("transition", "")).lower()
    if "flash" in label:
        return "flash"
    if "wipe" in label or "slide" in label:
        return "wipe"
    if "crossfade" in label or "cross-fade" in label or "dissolve" in label:
        return "crossfade"
    if "dip" in label:
        return "dip_to_black"
    return "cut"


def _wrap_overlay_text(value: Any, *, width: int = 30, maximum: int = 100) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()[:maximum]
    return "\n".join(textwrap.wrap(text, width=width, break_long_words=True)[:2]) if text else ""


def _opening_title(plan: dict[str, Any]) -> str:
    title = str(plan.get("plan_title", "")).strip()
    if ":" in title:
        title = title.split(":", 1)[1].strip()
    title = re.sub(r"\bdraft\b", "", title, flags=re.IGNORECASE)
    return _wrap_overlay_text(title, width=28, maximum=70)


def _closing_card_text(plan: dict[str, Any]) -> str:
    raw = str(plan.get("closing_card", "") or "").strip()
    if not raw:
        return ""
    if any(token in raw.lower() for token in ("verify before use", "draft closing card", "placeholder")):
        quoted = re.search(r"""['"]([^'"]{1,100})['"]""", raw)
        raw = quoted.group(1) if quoted else ""
    return _wrap_overlay_text(raw, width=28, maximum=90)


def _escape_filter_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _drawtext_filter(text_path: Path, *, fontsize: int, y: str, start: float, end: float,
                     boxborderw: int = 18, boxcolor: str = "black@0.64") -> str:
    active_end = max(start + 0.12, end)
    fade_in = min(0.18, max(0.06, (active_end - start) / 5))
    fade_out = min(0.22, max(0.06, (active_end - start) / 5))
    fade_out_start = max(start + fade_in, active_end - fade_out)
    alpha = (
        f"if(lt(t,{start:.3f}),0,"
        f"if(lt(t,{start + fade_in:.3f}),(t-{start:.3f})/{fade_in:.3f},"
        f"if(gt(t,{fade_out_start:.3f}),({active_end:.3f}-t)/{fade_out:.3f},1)))"
    )
    return (
        f"drawtext=fontfile={FONT_FILE}:textfile='{_escape_filter_path(text_path)}':"
        f"expansion=none:fontcolor=white:fontsize={fontsize}:"
        "borderw=2:bordercolor=black@0.78:box=1:"
        f"boxcolor={boxcolor}:boxborderw={boxborderw}:"
        f"x=(w-text_w)/2:y={y}:line_spacing=8:"
        f"alpha='{alpha}':enable='between(t,{start:.3f},{active_end:.3f})'"
    )


def _source_has_audio(source: Path, ffprobe: str) -> bool:
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=index", "-of", "csv=p=0", str(source)],
            capture_output=True, text=True, timeout=30, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RenderError("FFprobe could not inspect the source audio stream") from exc
    return bool((result.stdout or "").strip())


def _transition_parameters(effect: str, previous_duration: float, next_duration: float) -> tuple[str, float]:
    name, requested = TRANSITION_PROFILES.get(effect, TRANSITION_PROFILES["cut"])
    return name, min(requested, max(1 / 30, min(previous_duration, next_duration) / 3))


def _build_join_graph(clips: list[dict[str, Any]], durations: list[float], *,
                      has_audio: bool) -> tuple[str, str, str | None, float]:
    parts: list[str] = []
    for index in range(len(clips)):
        parts.append(f"[{index}:v]setpts=PTS-STARTPTS,fps=30,format=yuv420p,settb=AVTB[v{index}]")
        if has_audio:
            parts.append(f"[{index}:a]asetpts=PTS-STARTPTS[a{index}]")
    current_video = "v0"
    current_audio = "a0" if has_audio else None
    accumulated_duration = durations[0]
    for index in range(1, len(clips)):
        effect = clips[index]["transition_effect"]
        next_video = f"vx{index}"
        overlap = 0.0

        if effect == "cut":
            # A hard cut has no overlap. Use concat instead of a one-frame
            # xfade: FFmpeg's xfade can truncate the video timeline when
            # chained after an earlier xfade.
            parts.append(
                f"[{current_video}][v{index}]concat=n=2:v=1:a=0[{next_video}]"
            )
            if has_audio and current_audio is not None:
                next_audio = f"ax{index}"
                parts.append(
                    f"[{current_audio}][a{index}]concat=n=2:v=0:a=1[{next_audio}]"
                )
                current_audio = next_audio
        else:
            transition, overlap = _transition_parameters(
                effect, durations[index - 1], durations[index]
            )
            offset = max(0.0, accumulated_duration - overlap)
            parts.append(
                f"[{current_video}][v{index}]xfade=transition={transition}:"
                f"duration={overlap:.3f}:offset={offset:.3f}[{next_video}]"
            )
            if has_audio and current_audio is not None:
                next_audio = f"ax{index}"
                parts.append(
                    f"[{current_audio}][a{index}]acrossfade=d={overlap:.3f}:"
                    f"c1=tri:c2=tri[{next_audio}]"
                )
                current_audio = next_audio

        current_video = next_video
        accumulated_duration += durations[index] - overlap
    return ";".join(parts), current_video, current_audio, accumulated_duration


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
        visual_effect = str(clip.get("visual_effect", "clean")).strip().lower()
        if visual_effect not in VISUAL_EFFECTS:
            raise RenderError("Render plan contains an unsupported visual effect")
        transition_effect = _normalise_transition_effect(clip)
        validated_clips.append({
            "candidate_id": candidate_id, "start": start, "end": end, "duration": duration,
            "visual_effect": visual_effect, "transition_effect": transition_effect,
            "caption_overlay": _wrap_overlay_text(clip.get("caption_overlay", ""), width=30, maximum=100),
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

    music_selection = plan.get("music_selection", {"enabled": False, "segments": []})
    if not isinstance(music_selection, dict):
        raise RenderError("Render plan music selection is invalid")
    if music_selection.get("enabled"):
        segments = music_selection.get("segments")
        if not isinstance(segments, list) or not 1 <= len(segments) <= 3:
            raise RenderError("Autonomous render must contain one to three music segments")
        previous_end = 0.0
        for segment in segments:
            if not isinstance(segment, dict):
                raise RenderError("Render plan contains an invalid music segment")
            relative = PurePosixPath(str(segment.get("relative_path", "")).replace("\\", "/"))
            if (
                relative.is_absolute()
                or not relative.parts
                or any(part in ("", ".", "..") for part in relative.parts)
                or relative.parts[0].endswith(":")
            ):
                raise RenderError("Music selection contains an unsafe relative path")
            try:
                start = float(segment["start_seconds"])
                end = float(segment["end_seconds"])
                source_offset = float(segment.get("source_offset_seconds", 0))
                volume = float(segment.get("volume", 0.16))
            except (KeyError, TypeError, ValueError) as exc:
                raise RenderError("Music segment contains invalid timing or volume") from exc
            if (
                not math.isfinite(start) or not math.isfinite(end)
                or not math.isfinite(source_offset) or not math.isfinite(volume)
                or start < 0 or end <= start or source_offset < 0
                or start < previous_end - 0.01
                or end > target + 0.5
                or volume < 0.01 or volume > 0.35
                or not segment.get("rights_verified")
                or not str(segment.get("license_name", "")).strip()
                or not str(segment.get("rights_holder", "")).strip()
                or not str(segment.get("attribution", "")).strip()
                or not isinstance(segment.get("allowed_platforms"), list)
                or not set(platforms).issubset(set(segment.get("allowed_platforms", [])))
                or int(segment.get("file_size", 0)) <= 0
                or int(segment.get("mtime_ns", -1)) < 0
            ):
                raise RenderError("Music segment failed rights, timing, or level validation")
            previous_end = end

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
        "music_selection": music_selection,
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


def resolve_music_segments(
    music_selection: dict[str, Any],
    music_dir: Path | None,
    *,
    required_platforms: list[str] | None = None,
) -> list[tuple[Path, dict[str, Any]]]:
    segments = music_selection.get("segments", [])
    if not music_selection.get("enabled") or not segments:
        return []
    if music_dir is None:
        raise RenderError("Autonomous plan selected music but the worker music directory is not configured")
    try:
        root = music_dir.expanduser().resolve(strict=True)
    except OSError as exc:
        raise RenderError("Music library mount is not available to the rendering worker") from exc
    if not root.is_dir():
        raise RenderError("Music library path is not a directory")

    resolved_segments: list[tuple[Path, dict[str, Any]]] = []
    for segment in segments:
        relative = PurePosixPath(str(segment.get("relative_path", "")).replace("\\", "/"))
        if (
            relative.is_absolute()
            or not relative.parts
            or any(part in ("", ".", "..") for part in relative.parts)
            or relative.parts[0].endswith(":")
        ):
            raise RenderError("Music selection contains an unsafe relative path")
        track = root.joinpath(*relative.parts)
        if track.is_symlink():
            raise RenderError("Music selection cannot use a symbolic-link track")
        try:
            resolved = track.resolve(strict=True)
            resolved.relative_to(root)
            stat = resolved.stat()
        except (OSError, ValueError) as exc:
            raise RenderError("Selected music track is missing or outside the music library") from exc
        if not resolved.is_file():
            raise RenderError("Selected music track is not a regular file")
        if stat.st_size != int(segment["file_size"]) or stat.st_mtime_ns != int(segment["mtime_ns"]):
            raise RenderError("Selected music track changed after the catalog was synchronized")

        # Re-read the sidecar immediately before use. The database's last
        # catalog snapshot is not sufficient if rights metadata was edited
        # after machine approval or while the render was queued.
        metadata = read_track_metadata(resolved)
        if (
            not metadata.get("rights_verified")
            or metadata.get("metadata_error")
            or metadata.get("commercial_use") is not True
            or metadata.get("license_name") != segment.get("license_name")
            or metadata.get("rights_holder") != segment.get("rights_holder")
            or metadata.get("attribution") != segment.get("attribution")
            or metadata.get("license_url") != segment.get("license_url")
        ):
            raise RenderError("Selected music rights sidecar is missing, changed, or no longer eligible")
        allowed_platforms = set(metadata.get("allowed_platforms") or [])
        if not set(required_platforms or []).issubset(allowed_platforms):
            raise RenderError("Selected music license does not cover every export platform")
        resolved_segments.append((resolved, segment))
    return resolved_segments


def _mix_background_music(
    video_path: Path,
    segments: list[tuple[Path, dict[str, Any]]],
    duration: float,
    *,
    ffmpeg: str,
    ffprobe: str,
    game_audio_present: bool,
    duck_game_audio: bool = True,
) -> None:
    if not segments:
        return
    temporary = video_path.with_name(video_path.stem + ".music-mix.mp4")
    temporary.unlink(missing_ok=True)
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video_path)]
    filters: list[str] = []
    music_labels: list[str] = []
    for index, (track_path, segment) in enumerate(segments, start=1):
        command += ["-stream_loop", "-1", "-i", str(track_path)]
        start = float(segment["start_seconds"])
        end = float(segment["end_seconds"])
        source_offset = float(segment.get("source_offset_seconds", 0))
        segment_duration = end - start
        volume = float(segment.get("volume", 0.16))
        fade_in = min(float(segment.get("fade_in_seconds", 0.8)), segment_duration / 2)
        fade_out = min(float(segment.get("fade_out_seconds", 1.0)), segment_duration / 2)
        fade_out_start = max(0.0, segment_duration - fade_out)
        delay_ms = max(0, int(round(start * 1000)))
        label = f"music{index}"
        filters.append(
            f"[{index}:a:0]atrim=start={source_offset:.3f}:duration={segment_duration:.3f},"
            f"asetpts=PTS-STARTPTS,volume={volume:.3f},"
            f"afade=t=in:st=0:d={fade_in:.3f},"
            f"afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f},"
            f"adelay={delay_ms}|{delay_ms},apad=pad_dur={duration:.3f},"
            f"atrim=duration={duration:.3f}[{label}]"
        )
        music_labels.append(f"[{label}]")

    if len(music_labels) == 1:
        filters.append(f"{music_labels[0]}anull[bgm]")
    else:
        filters.append(
            "".join(music_labels)
            + f"amix=inputs={len(music_labels)}:duration=longest:normalize=0[bgm]"
        )

    if game_audio_present and duck_game_audio:
        filters.append(
            "[0:a:0]asplit=2[game][sidechain];"
            "[bgm][sidechain]sidechaincompress=threshold=0.025:ratio=4:attack=20:release=400[ducked];"
            "[game][ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]"
        )
    elif game_audio_present:
        filters.append(
            "[0:a:0]volume=1.0[game];"
            "[game][bgm]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]"
        )
    else:
        filters.append("[bgm]alimiter=limit=0.95[aout]")

    command += [
        "-filter_complex", ";".join(filters),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-t", f"{duration:.3f}", "-movflags", "+faststart",
        "-f", "mp4", str(temporary),
    ]
    _run(command, timeout=900)
    if not temporary.is_file() or temporary.stat().st_size < 1024:
        temporary.unlink(missing_ok=True)
        raise RenderError("FFmpeg did not produce a valid music-mixed export")
    os.replace(temporary, video_path)


def _video_filter(width: int, height: int, visual_effect: str = "clean",
                  overlay_filters: list[str] | None = None) -> str:
    # Keep the complete gameplay frame visible; grade and overlays never crop it.
    grade = VISUAL_FILTERS.get(visual_effect, VISUAL_FILTERS["clean"])
    overlays = "," + ",".join(overlay_filters) if overlay_filters else ""
    return (
        f"[0:v:0]split=2[background][foreground];"
        f"[background]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},boxblur=18:2[background_blur];"
        f"[foreground]scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"{grade}[fit];"
        f"[background_blur][fit]overlay=(W-w)/2:(H-h)/2{overlays},"
        f"fps=30,setsar=1,format=yuv420p[video]"
    )

def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def build_render_file(
    payload: dict[str, Any], scratch_dir: Path, *, ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe", prefer_nvenc: bool = False,
    progress: Callable[[int, str], None] | None = None,
    music_dir: Path | None = None,
) -> dict[str, Any]:
    """Render approved cuts with HUD-safe grading, overlays and transitions."""
    validated = validate_render_payload(payload)
    source = resolve_verified_source(payload, scratch_dir)
    reporter = progress or (lambda _percent, _message: None)
    width, height = ALLOWED_RESOLUTIONS[validated["resolution"]]
    has_audio = _source_has_audio(source, ffprobe)
    work_dir = scratch_dir / "renders" / validated["id"]
    if work_dir.exists():
        for item in sorted(work_dir.rglob("*"), reverse=True):
            if item.is_file() or item.is_symlink():
                item.unlink(missing_ok=True)
            elif item.is_dir():
                item.rmdir()
    work_dir.mkdir(parents=True, exist_ok=True)
    plan = validated["plan"]
    opening_title, closing_card = _opening_title(plan), _closing_card_text(plan)
    brand_path = work_dir / "brand.txt"
    brand_path.write_text("SAVAGEEDITOR", encoding="utf-8")
    segment_paths: list[Path] = []
    clip_durations: list[float] = []
    clips = validated["clips"]

    for index, clip in enumerate(clips, start=1):
        output = work_dir / f"cut-{index:02d}.mp4"
        segment_paths.append(output)
        duration = float(clip["duration"])
        clip_durations.append(duration)
        overlays = [_drawtext_filter(
            brand_path, fontsize=25, y="h*0.055", start=0.0, end=duration,
            boxborderw=10, boxcolor="black@0.42",
        )]
        if clip["caption_overlay"]:
            caption_path = work_dir / f"caption-{index:02d}.txt"
            caption_path.write_text(clip["caption_overlay"], encoding="utf-8")
            overlays.append(_drawtext_filter(
                caption_path, fontsize=52, y="h*0.805", start=0.18,
                end=min(3.6, duration - 0.12), boxborderw=22, boxcolor="black@0.70",
            ))
        if index == 1 and opening_title:
            title_path = work_dir / "opening-title.txt"
            title_path.write_text(opening_title, encoding="utf-8")
            overlays.append(_drawtext_filter(
                title_path, fontsize=42, y="h*0.685", start=0.10,
                end=min(1.85, duration - 0.12), boxborderw=15, boxcolor="black@0.52",
            ))
        if index == len(clips) and closing_card:
            closing_path = work_dir / "closing-card.txt"
            closing_path.write_text(closing_card, encoding="utf-8")
            overlays.append(_drawtext_filter(
                closing_path, fontsize=44, y="h*0.695", start=max(0.0, duration - 2.0),
                end=duration, boxborderw=18, boxcolor="black@0.70",
            ))
        reporter(5 + int(65 * (index - 1) / len(clips)), f"Rendering styled cut {index} of {len(clips)}")
        video_graph = _video_filter(width, height, clip["visual_effect"], overlays)
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{clip['start']:.3f}", "-i", str(source), "-t", f"{duration:.3f}",
            "-filter_complex", video_graph, "-map", "[video]",
        ]
        if has_audio:
            fade_out = max(0.0, duration - 0.16)
            command += [
                "-map", "0:a:0", "-af",
                "loudnorm=I=-16:TP=-1.5:LRA=11,"
                f"afade=t=in:st=0:d=0.10,afade=t=out:st={fade_out:.3f}:d=0.14",
                "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            ]
        command += [
            "-r", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-video_track_timescale", "90000", "-avoid_negative_ts", "make_zero",
            "-f", "mp4",
        ]
        if prefer_nvenc:
            try:
                _run(command + ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "22", "-b:v", "0", str(output)])
            except RenderError:
                output.unlink(missing_ok=True)
                _run(command + ["-c:v", "libx264", "-preset", "fast", "-crf", "20", str(output)])
        else:
            _run(command + ["-c:v", "libx264", "-preset", "fast", "-crf", "20", str(output)])
        if not output.is_file() or output.stat().st_size < 64:
            raise RenderError(f"FFmpeg did not produce a valid file for cut {index}")

    reporter(76, "Joining styled cuts with approved transitions")
    output = work_dir / f"savageeditor-{validated['job_id']}-{validated['resolution']}.mp4"
    if len(segment_paths) == 1:
        output.write_bytes(segment_paths[0].read_bytes())
        expected_duration = clip_durations[0]
    else:
        graph, video_label, audio_label, expected_duration = _build_join_graph(clips, clip_durations, has_audio=has_audio)
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        for segment in segment_paths:
            command += ["-i", str(segment)]
        command += ["-filter_complex", graph, "-map", f"[{video_label}]"]
        if has_audio and audio_label:
            command += ["-map", f"[{audio_label}]", "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
        command += ["-r", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    "-video_track_timescale", "90000", "-f", "mp4"]
        if prefer_nvenc:
            try:
                _run(command + ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "22", "-b:v", "0", str(output)], timeout=1800)
            except RenderError:
                output.unlink(missing_ok=True)
                _run(command + ["-c:v", "libx264", "-preset", "fast", "-crf", "20", str(output)], timeout=1800)
        else:
            _run(command + ["-c:v", "libx264", "-preset", "fast", "-crf", "20", str(output)], timeout=1800)

    if not output.is_file():
        raise RenderError("FFmpeg did not produce the final export")

    music_tracks = resolve_music_segments(
        validated["music_selection"],
        music_dir,
        required_platforms=validated["platforms"],
    )
    music_applied = bool(music_tracks)
    if music_applied:
        reporter(82, "Mixing selected licensed music with gameplay audio")
        _mix_background_music(
            output,
            music_tracks,
            expected_duration,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            game_audio_present=has_audio,
            duck_game_audio=bool(validated["music_selection"].get("duck_game_audio", True)),
        )
        has_audio = True

    size_bytes = output.stat().st_size
    if size_bytes < 1024 or size_bytes > MAX_RENDER_BYTES:
        raise RenderError("Final export size is outside the permitted 1 KiB–2 GiB range")
    try:
        probe = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name,width,height,duration",
             "-of", "json", str(output)],
            capture_output=True, text=True, timeout=60, check=True,
        )
        probe_data = json.loads(probe.stdout or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise RenderError("FFprobe could not verify the final export") from exc
    streams = probe_data.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    try:
        container_duration = float(probe_data.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        container_duration = 0.0

    if not video or video.get("codec_name") != "h264":
        raise RenderError("Final export does not contain an H.264 video stream")
    if int(video.get("width") or 0) != width or int(video.get("height") or 0) != height:
        raise RenderError("Final export dimensions do not match the approved resolution")
    if has_audio and (not audio or audio.get("codec_name") != "aac"):
        raise RenderError("Final export does not contain the expected AAC gameplay audio")

    duration_tolerance = max(0.5, expected_duration * 0.01)

    def verify_stream_duration(stream: dict[str, Any], label: str) -> float:
        try:
            stream_duration = float(stream.get("duration") or 0)
        except (TypeError, ValueError):
            stream_duration = 0.0
        if not math.isfinite(stream_duration) or stream_duration <= 0:
            raise RenderError(f"Final export {label} stream duration is missing or invalid")
        if abs(stream_duration - expected_duration) > duration_tolerance:
            raise RenderError(
                f"Final export {label} stream duration does not match the approved edit plan "
                f"(expected about {expected_duration:.3f}s, got {stream_duration:.3f}s)"
            )
        return stream_duration

    video_duration = verify_stream_duration(video, "video")
    if has_audio and audio is not None:
        verify_stream_duration(audio, "audio")
    if (
        not math.isfinite(container_duration)
        or container_duration <= 0
        or abs(container_duration - expected_duration) > duration_tolerance
    ):
        raise RenderError("Final export container duration does not match the approved edit plan")
    reporter(90, "Styled final export encoded and verified")
    return {
        "path": output, "size_bytes": size_bytes, "sha256": sha256_file(output),
        "duration_seconds": round(video_duration, 3), "width": width, "height": height,
        "platforms": validated["platforms"], "resolution": validated["resolution"],
        "codec": "h264", "audio_codec": "aac" if has_audio else None,
    }