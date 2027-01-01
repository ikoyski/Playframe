from __future__ import annotations

import array
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Any

from .game_profiles.detector import (
    extract_events_from_text, extract_profile_events, normalize_ocr_text, resolve_game_profile,
)
from .game_profiles.registry import get_game_profile
from .multimodal_evaluator import evaluate_candidate_intelligence

ANALYZER_VERSION = "0.6.0"
DEFAULT_SAMPLE_INTERVAL_SECONDS = 3.0
MAX_SAMPLED_FRAMES = 360
MAX_CANDIDATES = 30
MAX_SCENE_CHANGES = 160
MAX_AUDIO_PEAKS = 16

ProgressCallback = Callable[[int, str], None]


class AnalysisError(RuntimeError):
    pass


def extract_mlbb_events(
    text: str,
    timestamp_seconds: float,
    seen: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper for callers that explicitly request MLBB cues."""
    return extract_events_from_text(text, timestamp_seconds, get_game_profile("mlbb"), seen)


def build_candidates(
    duration_seconds: float,
    ocr_events: list[dict[str, Any]],
    scene_changes: list[float],
    audio_peaks: list[dict[str, Any]],
    game_profile: str = "mlbb",
) -> list[dict[str, Any]]:
    profile = get_game_profile(game_profile)
    anchors: list[dict[str, Any]] = []
    for event in ocr_events:
        anchors.append({
            "time": float(event["timestamp_seconds"]),
            "kind": "ocr",
            "weight": float(event.get("weight", 0.55)),
            "event": event,
        })
    for peak in audio_peaks:
        anchors.append({
            "time": float(peak["timestamp_seconds"]),
            "kind": "audio",
            "weight": float(peak.get("confidence", 0.48)),
            "event": peak,
        })
    if not anchors:
        return []

    anchors.sort(key=lambda item: item["time"])
    clusters: list[list[dict[str, Any]]] = []
    for anchor in anchors:
        if not clusters or anchor["time"] - clusters[-1][-1]["time"] > 14.0:
            clusters.append([anchor])
        else:
            clusters[-1].append(anchor)

    candidates: list[dict[str, Any]] = []
    for cluster in clusters:
        peak = max(cluster, key=lambda item: item["weight"])
        peak_time = max(0.0, min(duration_seconds, peak["time"]))
        start = max(0.0, peak_time - 12.0)
        end = min(duration_seconds, peak_time + 18.0)
        if end - start < 8.0:
            start = max(0.0, end - 8.0)

        ocr = [item["event"] for item in cluster if item["kind"] == "ocr"]
        audio = [item["event"] for item in cluster if item["kind"] == "audio"]
        nearby_scenes = [
            round(float(value), 2)
            for value in scene_changes
            if start <= float(value) <= end
        ][:12]
        signal_types = set(item["kind"] for item in cluster)
        score = max(item["weight"] for item in cluster)
        if len(signal_types) > 1:
            score += 0.06
        if len(cluster) > 1:
            score += min(0.05, 0.015 * (len(cluster) - 1))
        score = min(0.99, score)

        strongest_event = max(ocr, key=lambda item: item.get("weight", 0)) if ocr else None
        title = (
            f"{profile.short_name} {strongest_event['label'].title()} moment"
            if strongest_event
            else "High-activity gameplay moment"
        )
        evidence: list[str] = []
        if ocr:
            evidence.append(f"{profile.profile_id}_ocr")
        if audio:
            evidence.append("audio_peak")
        if nearby_scenes:
            evidence.append("scene_change")

        candidates.append({
            "candidate_id": "",
            "title": title,
            "start_seconds": round(start, 2),
            "end_seconds": round(end, 2),
            "peak_seconds": round(peak_time, 2),
            "confidence": round(score, 3),
            "confidence_basis": "heuristic evidence score; review before editing",
            "evidence_types": evidence,
            "ocr_events": ocr[:8],
            "audio_peaks": audio[:5],
            "scene_changes": nearby_scenes,
        })

    candidates.sort(key=lambda item: (-item["confidence"], item["start_seconds"]))
    candidates = candidates[:MAX_CANDIDATES]
    candidates.sort(key=lambda item: item["start_seconds"])
    for index, candidate in enumerate(candidates, start=1):
        candidate["candidate_id"] = f"H{index:03d}"
    return candidates


def _parse_ffmpeg_time(value: str) -> float | None:
    try:
        hours, minutes, seconds = value.strip().split(":")
        return (int(hours) * 3600) + (int(minutes) * 60) + float(seconds)
    except (ValueError, TypeError):
        return None


def _run_ffmpeg_with_progress(
    command: list[str],
    duration_seconds: float,
    progress: ProgressCallback,
    progress_start: int,
    progress_span: int,
    label: str,
) -> list[str]:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    tail: list[str] = []
    scene_markers: list[str] = []
    last_report = time.monotonic()
    last_seconds = 0.0
    try:
        assert process.stdout is not None
        for line in process.stdout:
            line = line.rstrip()
            if line:
                tail.append(line)
                if len(tail) > 30:
                    tail.pop(0)
                scene_match = re.search(r"pts_time:([0-9]+(?:\.[0-9]+)?)", line)
                if scene_match and len(scene_markers) < MAX_SCENE_CHANGES:
                    scene_markers.append("SCENE_TIME:" + scene_match.group(1))
            if line.startswith("out_time_ms="):
                try:
                    last_seconds = max(last_seconds, int(line.split("=", 1)[1]) / 1_000_000)
                except ValueError:
                    pass
            elif line.startswith("out_time="):
                parsed = _parse_ffmpeg_time(line.split("=", 1)[1])
                if parsed is not None:
                    last_seconds = max(last_seconds, parsed)
            now = time.monotonic()
            if now - last_report >= 10:
                fraction = min(1.0, last_seconds / max(duration_seconds, 1.0))
                pct = progress_start + int(progress_span * fraction)
                progress(pct, f"{label} ({int(last_seconds)}s / {int(duration_seconds)}s)")
                last_report = now
        return_code = process.wait()
    except Exception:
        process.kill()
        process.wait()
        raise
    if return_code != 0:
        detail = " | ".join(tail[-8:]) or "no FFmpeg diagnostic output"
        raise AnalysisError(f"FFmpeg failed during {label.lower()}: {detail}")
    return tail + scene_markers


def probe_media(media_path: Path) -> dict[str, Any]:
    command = [
        os.getenv("FFPROBE", "ffprobe"),
        "-v", "error",
        "-show_entries",
        "format=duration,format_name,size:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
        "-of", "json",
        str(media_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60, check=True)
    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if not video:
        raise AnalysisError("No video stream was found in the staged recording")
    duration = float(payload.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise AnalysisError("FFprobe did not return a valid video duration")
    return {
        "duration_seconds": round(duration, 3),
        "format_name": payload.get("format", {}).get("format_name"),
        "size_bytes": int(payload.get("format", {}).get("size") or media_path.stat().st_size),
        "video": {
            "codec": video.get("codec_name"),
            "width": video.get("width"),
            "height": video.get("height"),
            "frame_rate": video.get("r_frame_rate"),
        },
        "audio": None if not audio else {
            "codec": audio.get("codec_name"),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
        },
    }


def _sample_frames(
    media_path: Path,
    output_dir: Path,
    duration: float,
    progress: ProgressCallback,
) -> tuple[list[Path], float]:
    interval = max(
        DEFAULT_SAMPLE_INTERVAL_SECONDS,
        duration / MAX_SAMPLED_FRAMES,
    )
    interval = round(interval, 2)
    pattern = str(output_dir / "frame-%05d.jpg")
    command = [
        os.getenv("FFMPEG", "ffmpeg"),
        "-hide_banner", "-loglevel", "error", "-nostats",
        "-i", str(media_path),
        "-vf", f"fps=1/{interval},scale=960:-2",
        "-q:v", "5",
        "-frames:v", str(MAX_SAMPLED_FRAMES),
        "-progress", "pipe:1", "-stats_period", "5",
        pattern,
    ]
    _run_ffmpeg_with_progress(
        command, duration, progress, 8, 22, "Sampling representative frames"
    )
    frames = sorted(output_dir.glob("frame-*.jpg"))
    if not frames:
        raise AnalysisError("FFmpeg did not produce any analysis frames")
    return frames[:MAX_SAMPLED_FRAMES], interval


def _read_ocr_samples(
    frames: list[Path],
    interval: float,
    progress: ProgressCallback,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Read sampled UI text once so identification and all profiles share the same OCR work."""
    tesseract = shutil.which(os.getenv("TESSERACT", "tesseract"))
    if not tesseract:
        warnings.append("Tesseract OCR is unavailable; profile-specific visual event detection was skipped")
        return []

    samples: list[dict[str, Any]] = []
    last_report = time.monotonic()
    for index, frame in enumerate(frames):
        timestamp = index * interval
        try:
            result = subprocess.run(
                [tesseract, str(frame), "stdout", "-l", "eng", "--psm", "11"],
                capture_output=True,
                text=True,
                timeout=12,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                samples.append({"timestamp_seconds": round(timestamp, 2), "text": result.stdout[:4000]})
        except subprocess.TimeoutExpired:
            warnings.append(f"OCR timed out on sample frame {index + 1}")
        if time.monotonic() - last_report >= 8 or index == len(frames) - 1:
            pct = 30 + int(28 * ((index + 1) / max(len(frames), 1)))
            progress(pct, f"Reading gameplay UI with OCR ({index + 1}/{len(frames)} frames)")
            last_report = time.monotonic()
    return samples[:MAX_SAMPLED_FRAMES]


def _detect_scene_changes(
    media_path: Path,
    duration: float,
    progress: ProgressCallback,
) -> list[float]:
    threshold = os.getenv("PLAYFRAME_SCENE_THRESHOLD", "0.32")
    command = [
        os.getenv("FFMPEG", "ffmpeg"),
        "-hide_banner", "-loglevel", "info", "-nostats",
        "-i", str(media_path),
        "-an",
        "-vf", f"select='gt(scene,{threshold})',showinfo",
        "-f", "null", "-",
        "-progress", "pipe:1", "-stats_period", "5",
    ]
    lines = _run_ffmpeg_with_progress(
        command, duration, progress, 58, 18, "Detecting scene changes"
    )
    scene_times: list[float] = []
    for line in lines:
        if line.startswith("SCENE_TIME:"):
            scene_times.append(round(float(line.split(":", 1)[1]), 2))
    return sorted(set(scene_times))[:MAX_SCENE_CHANGES]


def _audio_activity(
    media_path: Path,
    duration: float,
    has_audio: bool,
    progress: ProgressCallback,
) -> list[dict[str, Any]]:
    if not has_audio:
        return []
    command = [
        os.getenv("FFMPEG", "ffmpeg"),
        "-hide_banner", "-loglevel", "error",
        "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", "8000",
        "-f", "s16le", "pipe:1",
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    levels: list[tuple[int, float, int]] = []
    assert process.stdout is not None
    window = 0
    last_report = time.monotonic()
    try:
        while True:
            raw = process.stdout.read(16_000)
            if not raw:
                break
            usable = raw[: len(raw) - (len(raw) % 2)]
            samples = array.array("h")
            samples.frombytes(usable)
            if not samples:
                continue
            squared = sum(int(value) * int(value) for value in samples)
            rms = math.sqrt(squared / len(samples))
            peak = max(abs(int(value)) for value in samples)
            levels.append((window, rms, peak))
            window += 1
            if time.monotonic() - last_report >= 10:
                pct = 78 + int(10 * min(1.0, window / max(duration, 1.0)))
                progress(pct, f"Measuring audio activity ({window}s sampled)")
                last_report = time.monotonic()
        return_code = process.wait()
    except Exception:
        process.kill()
        process.wait()
        raise
    if return_code != 0:
        return []

    if not levels:
        return []
    baseline = statistics.median(item[1] for item in levels)
    threshold = max(450.0, baseline * 1.65)
    peaks = [
        item for item in levels
        if item[1] >= threshold and item[2] >= 900
    ]
    peaks.sort(key=lambda item: item[1], reverse=True)
    selected = peaks[:MAX_AUDIO_PEAKS]
    result: list[dict[str, Any]] = []
    for second, rms, peak in selected:
        ratio = rms / max(baseline, 1.0)
        confidence = min(0.68, 0.42 + max(0.0, ratio - 1.0) * 0.05)
        result.append({
            "timestamp_seconds": round(float(second), 2),
            "rms": round(rms, 1),
            "sample_peak": int(peak),
            "confidence": round(confidence, 3),
        })
    return sorted(result, key=lambda item: item["timestamp_seconds"])


def analyze_video(
    media_path: Path,
    game_profile: str = "auto",
    progress: ProgressCallback | None = None,
    *,
    stage3_vision_provider: str = "local",
    vision_request: Callable[[str, str, list[str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    reporter = progress or (lambda _percent, _message: None)
    media_path = Path(media_path).resolve(strict=True)
    warnings: list[str] = []
    reporter(3, "Reading staged recording metadata")
    metadata = probe_media(media_path)
    duration = metadata["duration_seconds"]

    with tempfile.TemporaryDirectory(prefix="savage-analysis-") as temporary:
        frame_dir = Path(temporary)
        frames, interval = _sample_frames(media_path, frame_dir, duration, reporter)
        ocr_available = bool(shutil.which(os.getenv("TESSERACT", "tesseract")))
        ocr_samples = _read_ocr_samples(frames, interval, reporter, warnings)
        scene_changes = _detect_scene_changes(media_path, duration, reporter)
        audio_peaks = _audio_activity(
            media_path, duration, metadata.get("audio") is not None, reporter
        )

        requested_profile = (game_profile or "auto").strip().lower()
        selected_vision_provider = (
            stage3_vision_provider if stage3_vision_provider in {"local", "openrouter"} else "local"
        )
        selected_vision_request = vision_request if selected_vision_provider == "openrouter" else None
        profile, game_detection = resolve_game_profile(
            requested_profile,
            ocr_samples,
            frames=frames,
            vision_request=selected_vision_request,
        )
        resolved_profile = profile.profile_id
        ocr_events = extract_profile_events(ocr_samples, profile)
        if game_detection.get("method") == "fallback":
            warnings.append(f"Unknown game profile '{requested_profile}'; using generic analysis")
        elif resolved_profile == "generic" and game_detection.get("method") in {
            "auto", "visual", "visual_unavailable"
        }:
            warnings.append(
                "OCR and the selected visual game detector could not confidently identify MLBB, CODM, "
                "World War Z or Left 4 Dead 2; generic activity analysis was selected."
            )
    
        candidates = build_candidates(
            duration, ocr_events, scene_changes, audio_peaks, game_profile=resolved_profile
        )
    
        pov_summary = evaluate_candidate_intelligence(
            candidates,
            frames,
            interval,
            progress=reporter,
            game_profile=resolved_profile,
            stage3_vision_provider=selected_vision_provider,
            vision_request=selected_vision_request,
        )
    reporter(96, "Preparing structured highlight candidate timeline")
    if pov_summary.get("status") == "not_configured":
        warnings.append(
            "Stage 3 vision is not configured; candidates remain unverified and autonomous planning will exclude them."
        )
    elif pov_summary.get("status") == "unavailable":
        warnings.append(
            "Stage 3 vision was unavailable; candidates remain unverified and autonomous planning will exclude them."
        )

    ocr_intelligence = pov_summary.get("ocr_intelligence", {})
    if isinstance(ocr_intelligence, dict) and ocr_intelligence.get("status") == "unavailable":
        warnings.append(
            "GLM-OCR enrichment was unavailable; the existing Tesseract OCR discovery results were retained."
        )

    return {
        "schema_version": 1,
        "engine_version": ANALYZER_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "game_profile_requested": requested_profile,
        "game_profile_resolved": resolved_profile,
        "selection_policy": "pov_outcome_priority",
        "stage3_vision_provider": selected_vision_provider,
        "game_profile_name": profile.display_name,
        "game_profile_context": {
            "display_name": profile.display_name,
            "highlight_priorities": list(profile.highlight_priorities),
            "caption_guidance": profile.caption_guidance,
            "hashtag_guidance": list(profile.hashtag_guidance),
        },
        "game_detection": game_detection,
        "media": metadata,
        "sampling": {
            "frame_interval_seconds": interval,
            "frames_sampled": len(frames),
            "max_frames": MAX_SAMPLED_FRAMES,
            "ocr_available": ocr_available,
        },
        "scene_changes": scene_changes,
        "audio_activity_peaks": audio_peaks,
        "ocr_samples_read": len(ocr_samples),
        "ocr_events": ocr_events,
        # Retain this legacy field for older dashboards/report consumers.
        "mlbb_ocr_events": ocr_events if resolved_profile == "mlbb" else [],
        "candidate_count": len(candidates),
        "pov_intelligence": pov_summary,
        "candidates": candidates,
        "warnings": warnings,
        "review_required": True,
        "notes": [
            "Candidates are heuristic suggestions, not automatically approved edits.",
            "OCR labels can be missed or misread; inspect source footage before rendering.",
            (
                "Stage 3 vision uses local Ollama; sampled frames remain on the worker."
                if selected_vision_provider == "local"
                else "Stage 3 Cloud vision sends only selected compressed JPEG frames from the worker to the Playframe server and then OpenRouter; the complete source recording is never uploaded."
            ),
            "Global HUD and audio events are triggers, not proof that the recorded player participated.",
            "No raw source media is uploaded to an AI provider.",
        ],
    }
