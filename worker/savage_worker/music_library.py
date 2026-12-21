from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from pathlib import Path
from typing import Any

LOG = logging.getLogger("savage-worker.music")
AUDIO_EXTENSIONS = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"}
ALLOWED_PLATFORMS = {"tiktok", "youtube_shorts"}
MAX_TRACKS = 500


def music_track_id(relative_path: str) -> str:
    return hashlib.sha256(relative_path.casefold().encode("utf-8")).hexdigest()[:32]


def _clean_text(value: Any, fallback: str = "", maximum: int = 240) -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = " ".join(value.split()).strip()[:maximum]
    return cleaned or fallback


def read_track_metadata(audio_path: Path) -> dict[str, Any]:
    """Read <audio filename>.json. Missing/invalid rights always means ineligible."""
    sidecar = Path(str(audio_path) + ".json")
    default = {
        "title": audio_path.stem[:160],
        "artist": "Unknown artist",
        "genre": "",
        "mood": [],
        "bpm": None,
        "rights_verified": False,
        "license_name": "",
        "rights_holder": "",
        "license_url": "",
        "attribution": "",
        "allowed_platforms": [],
        "commercial_use": False,
        "metadata_error": "Missing metadata sidecar",
    }
    if not sidecar.is_file() or sidecar.is_symlink():
        return default
    try:
        raw = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {**default, "metadata_error": f"Could not read metadata sidecar: {type(exc).__name__}"}
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        return {**default, "metadata_error": "Metadata sidecar must be an object with schema_version 1"}

    moods = raw.get("mood", [])
    if not isinstance(moods, list):
        moods = []
    moods = [_clean_text(value, maximum=48) for value in moods[:8]]
    moods = [value for value in moods if value]
    bpm = raw.get("bpm")
    if isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not 30 <= bpm <= 300:
        bpm = None
    else:
        bpm = round(float(bpm), 1)

    rights = raw.get("rights")
    if not isinstance(rights, dict):
        rights = {}
    platforms = rights.get("allowed_platforms", [])
    if not isinstance(platforms, list):
        platforms = []
    platforms = sorted({
        str(value).strip().lower()
        for value in platforms
        if isinstance(value, str) and str(value).strip().lower() in ALLOWED_PLATFORMS
    })
    verified = rights.get("verified") is True
    license_name = _clean_text(rights.get("license_name"), maximum=160)
    rights_holder = _clean_text(rights.get("rights_holder"), maximum=160)
    license_url = _clean_text(rights.get("license_url"), maximum=500)
    attribution = _clean_text(rights.get("attribution"), maximum=500)
    commercial_use = rights.get("commercial_use") is True

    metadata_error = ""
    if not verified:
        metadata_error = "Usage rights are not marked verified"
    elif not license_name or not rights_holder or not attribution:
        metadata_error = "Verified rights require license_name, rights_holder and attribution"
    elif not platforms:
        metadata_error = "Verified rights must allow TikTok and/or YouTube Shorts"
    elif not commercial_use:
        metadata_error = "License does not explicitly permit commercial use"

    return {
        "title": _clean_text(raw.get("title"), audio_path.stem, 160),
        "artist": _clean_text(raw.get("artist"), "Unknown artist", 160),
        "genre": _clean_text(raw.get("genre"), maximum=80),
        "mood": moods,
        "bpm": bpm,
        "rights_verified": verified,
        "license_name": license_name,
        "rights_holder": rights_holder,
        "license_url": license_url,
        "attribution": attribution,
        "allowed_platforms": platforms,
        "commercial_use": commercial_use,
        "metadata_error": metadata_error or None,
    }


def build_music_catalog(
    library_dir: Path,
    scratch_dir: Path,
    *,
    ffmpeg: str = "ffmpeg",
) -> list[dict[str, Any]]:
    """Discover tracks and create short MP3 previews in worker scratch."""
    root = library_dir.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Music library is not mounted: {root}")

    preview_dir = scratch_dir / "music-previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    tracks: list[dict[str, Any]] = []

    for audio_path in sorted(root.rglob("*")):
        if len(tracks) >= MAX_TRACKS:
            LOG.warning("Music library scan capped at %s tracks", MAX_TRACKS)
            break
        if not audio_path.is_file() or audio_path.is_symlink() or audio_path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        try:
            resolved = audio_path.resolve(strict=True)
            relative = resolved.relative_to(root).as_posix()
            stat = resolved.stat()
            if stat.st_size <= 0:
                continue
        except (OSError, ValueError):
            continue

        track_id = music_track_id(relative)
        metadata = read_track_metadata(resolved)
        preview_path = preview_dir / f"{track_id}-{stat.st_size}-{stat.st_mtime_ns}.mp3"
        preview_error = None
        if not preview_path.is_file() or preview_path.stat().st_size < 512:
            preview_path.unlink(missing_ok=True)
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(resolved), "-t", "20", "-vn",
                "-ac", "2", "-ar", "44100", "-b:a", "128k",
                "-f", "mp3", str(preview_path),
            ]
            try:
                subprocess.run(command, capture_output=True, text=True, timeout=90, check=True)
                if not preview_path.is_file() or preview_path.stat().st_size < 512:
                    raise RuntimeError("FFmpeg produced an empty preview")
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                preview_path.unlink(missing_ok=True)
                preview_error = f"Preview generation failed: {type(exc).__name__}"

        preview_sha256 = None
        if preview_path.is_file():
            digest = hashlib.sha256()
            with preview_path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            preview_sha256 = digest.hexdigest()

        tracks.append({
            "track_id": track_id,
            "relative_path": relative,
            "file_size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            **metadata,
            "preview_sha256": preview_sha256,
            "preview_error": preview_error,
            "preview_path": str(preview_path) if preview_sha256 else None,
        })
    return tracks
