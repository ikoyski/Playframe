from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

import requests

from .analyzer import analyze_video
from .game_profiles.registry import list_game_profiles
from .music_library import build_music_catalog
from .renderer import RenderError, build_render_file, sha256_file
from .youtube_publisher import (
    YouTubeUploadError,
    get_video_processing_status,
    upload_video_resumable,
)

LOG = logging.getLogger("playframe-worker")
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
AGENT_VERSION = "0.7.0"


class Worker:
    def __init__(self) -> None:
        self.api_url = os.getenv("PLAYFRAME_API_URL", "http://127.0.0.1:8100").rstrip("/")
        self.token = os.getenv("PLAYFRAME_WORKER_TOKEN", "")
        self.raw_dir = Path(os.getenv("PLAYFRAME_RAW_DIR", "./media/raw")).expanduser()
        # A separate writable bind mount is used only for explicit operator-approved deletion.
        # The normal raw intake mount remains read-only.
        self.raw_delete_dir = Path(os.getenv("PLAYFRAME_RAW_DELETE_DIR", "/media/raw-delete")).expanduser()
        self.scratch_dir = Path(os.getenv("PLAYFRAME_SCRATCH_DIR", "./scratch")).expanduser()
        self.output_dir = Path(os.getenv("PLAYFRAME_OUTPUT_DIR", "/media/output")).expanduser()
        self.music_dir = Path(os.getenv("PLAYFRAME_MUSIC_DIR", "/media/music")).expanduser()
        self.scan_interval = max(10, int(os.getenv("PLAYFRAME_SCAN_INTERVAL", "30")))
        self.stability_seconds = max(10, int(os.getenv("PLAYFRAME_STABILITY_SECONDS", "45")))
        self.worker_name = os.getenv("PLAYFRAME_WORKER_NAME", socket.gethostname() + "-renderer")
        # Container hostnames change when Docker recreates a container. The
        # configured worker name is the stable identity across restarts.
        self.worker_id = os.getenv("PLAYFRAME_WORKER_ID") or str(
            uuid.uuid5(uuid.NAMESPACE_DNS, f"playframe:{self.worker_name}")
        )
        self.min_free_bytes = max(0, int(os.getenv("PLAYFRAME_MIN_FREE_BYTES", str(512 * 1024 * 1024))))
        self.session = requests.Session()
        if self.token:
            self.session.headers.update({"Authorization": f"Bearer {self.token}"})
        self.session.headers.update({"User-Agent": f"Playframe-Worker/{AGENT_VERSION}"})
        self.observed: dict[str, tuple[int, int, float]] = {}
        self.registered: set[str] = set()
        self.scan_count = 0

    def request(self, method: str, path: str, timeout: float = 15, **kwargs: Any) -> requests.Response:
        response = self.session.request(method, self.api_url + path, timeout=timeout, **kwargs)
        response.raise_for_status()
        return response

    def ffprobe_metadata(self, file_path: Path) -> dict[str, Any]:
        result = subprocess.run(
            [
                os.getenv("FFPROBE", "ffprobe"),
                "-v", "error",
                "-show_entries", "format=duration,format_name",
                "-of", "json",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        metadata = json.loads(result.stdout or "{}")
        if not metadata.get("format"):
            raise ValueError("FFprobe did not find a readable media format")
        return metadata["format"]

    def capabilities(self) -> dict[str, Any]:
        ffmpeg_version = None
        ffprobe_available = False
        nvenc_available = False
        try:
            ffmpeg_version = subprocess.run(
                [os.getenv("FFMPEG", "ffmpeg"), "-version"],
                capture_output=True, text=True, timeout=10, check=True,
            ).stdout.splitlines()[0]
            encoders = subprocess.run(
                [os.getenv("FFMPEG", "ffmpeg"), "-hide_banner", "-encoders"],
                capture_output=True, text=True, timeout=15, check=True,
            ).stdout
            nvenc_available = "h264_nvenc" in encoders
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
        try:
            subprocess.run(["ffprobe", "-version"], capture_output=True, timeout=10, check=True)
            ffprobe_available = True
        except (OSError, subprocess.SubprocessError):
            pass
        usage = shutil.disk_usage(self.scratch_dir if self.scratch_dir.exists() else self.scratch_dir.parent)
        tesseract = shutil.which(os.getenv("TESSERACT", "tesseract"))
        tesseract_version = None
        if tesseract:
            try:
                tesseract_version = subprocess.run(
                    [tesseract, "--version"], capture_output=True, text=True,
                    timeout=10, check=True,
                ).stdout.splitlines()[0]
            except (OSError, subprocess.SubprocessError, IndexError):
                pass
        return {
            "agent_version": AGENT_VERSION,
            "game_profiles": list_game_profiles(),
            "platform": platform.platform(),
            "architecture": platform.machine(),
            "ffmpeg_version": ffmpeg_version,
            "ffprobe_available": ffprobe_available,
            "nvenc_available": nvenc_available,
            "tesseract_available": bool(tesseract),
            "tesseract_version": tesseract_version,
            "scratch_path": str(self.scratch_dir),
            "scratch_free_bytes": usage.free,
            "output_path": str(self.output_dir),
            "output_mount_available": self.output_dir.is_dir() and os.path.ismount(self.output_dir),
            "output_writable": self.output_dir.is_dir() and os.access(self.output_dir, os.W_OK),
        }

    def heartbeat(self) -> None:
        self.request(
            "POST",
            "/api/workers/heartbeat",
            json={
                "worker_id": self.worker_id,
                "name": self.worker_name,
                "hostname": socket.gethostname(),
                "capabilities": self.capabilities(),
                "scan_count": self.scan_count,
            },
        )

    def scan(self) -> None:
        if not self.raw_dir.is_dir():
            LOG.warning("Raw folder is not available: %s", self.raw_dir)
            self.scan_count = 0
            return
        now = time.monotonic()
        candidate_count = 0
        for path in self.raw_dir.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            try:
                stat = path.stat()
                relative = path.relative_to(self.raw_dir).as_posix()
            except (OSError, ValueError):
                continue
            candidate_count += 1
            observation = self.observed.get(relative)
            current = (stat.st_size, stat.st_mtime_ns)
            if observation is None or observation[:2] != current:
                self.registered.discard(relative)
                self.observed[relative] = (stat.st_size, stat.st_mtime_ns, now)
                continue
            stable_since = observation[2]
            if relative in self.registered or now - stable_since < self.stability_seconds:
                continue
            try:
                metadata = self.ffprobe_metadata(path)
                response = self.request(
                    "POST",
                    "/api/jobs",
                    json={
                        "source_path": relative,
                        "size_bytes": stat.st_size,
                        "modified_ns": stat.st_mtime_ns,
                        "game_profile": "auto",
                    },
                ).json()
                self.registered.add(relative)
                LOG.info(
                    "Registered %s (duration=%s, created=%s)",
                    relative,
                    metadata.get("duration", "unknown"),
                    response.get("created", False),
                )
            except (OSError, ValueError, requests.RequestException, subprocess.SubprocessError) as exc:
                LOG.warning("Could not register %s: %s", relative, exc)
        # This is the current number of unique candidate files, not a
        # cumulative count of every file observation across scan cycles.
        self.scan_count = candidate_count

    def report_job_progress(
        self,
        job_id: str,
        progress: float,
        message: str,
        *,
        status: str = "staging",
        staged_path: str | None = None,
        source_sha256: str | None = None,
        analysis_report: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "worker_id": self.worker_id,
            "status": status,
            "progress": progress,
            "message": message[:500],
        }
        if staged_path is not None:
            payload["staged_path"] = staged_path
        if source_sha256 is not None:
            payload["source_sha256"] = source_sha256
        if analysis_report is not None:
            payload["analysis_report"] = analysis_report
        self.request("POST", f"/api/jobs/{job_id}/progress", json=payload)

    @staticmethod
    def sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def stage_job(self, job: dict[str, Any]) -> dict[str, Any]:
        job_id = str(job.get("id", ""))
        if not re.fullmatch(r"[0-9a-f]{24}", job_id):
            raise ValueError("Server returned an invalid job identifier")

        raw_root = self.raw_dir.resolve()
        relative_text = str(job.get("source_path", "")).replace("\\", "/")
        relative = PurePosixPath(relative_text)
        if not relative.parts or relative.is_absolute() or any(
            part in ("", ".", "..") for part in relative.parts
        ) or relative.parts[0].endswith(":"):
            raise ValueError("Job source path is not a safe relative path")

        source = raw_root.joinpath(*relative.parts).resolve(strict=True)
        try:
            source.relative_to(raw_root)
        except ValueError as exc:
            raise ValueError("Job source resolves outside the configured raw folder") from exc
        if not source.is_file():
            raise ValueError("Job source is not a regular file")

        expected_size = int(job["source_size"])
        expected_mtime_ns = int(job["source_mtime_ns"])
        source_before = source.stat()
        if source_before.st_size != expected_size or source_before.st_mtime_ns != expected_mtime_ns:
            raise ValueError("Raw source changed after it was registered; refusing to stage it")
        if expected_size <= 0:
            raise ValueError("Raw source is empty")

        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(self.scratch_dir).free
        if free_bytes < expected_size + self.min_free_bytes:
            raise OSError(
                f"Insufficient scratch space: need {expected_size + self.min_free_bytes:,} bytes, "
                f"have {free_bytes:,} bytes"
            )

        job_dir = self.scratch_dir / "jobs" / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        destination = job_dir / source.name
        temporary = job_dir / (source.name + ".part")
        for stale in (temporary, destination):
            if stale.exists():
                stale.unlink()

        source_digest = hashlib.sha256()
        copied = 0
        last_report_at = time.monotonic()
        try:
            with source.open("rb") as input_file, temporary.open("wb") as output_file:
                while True:
                    chunk = input_file.read(8 * 1024 * 1024)
                    if not chunk:
                        break
                    output_file.write(chunk)
                    source_digest.update(chunk)
                    copied += len(chunk)

                    if time.monotonic() - last_report_at >= 15:
                        progress = min(95, int((copied / expected_size) * 95))
                        self.report_job_progress(
                            job_id,
                            progress,
                            f"Copying source to local SSD ({copied:,} of {expected_size:,} bytes)",
                        )
                        last_report_at = time.monotonic()
                output_file.flush()
                os.fsync(output_file.fileno())

            source_after = source.stat()
            if (
                copied != expected_size
                or source_after.st_size != source_before.st_size
                or source_after.st_mtime_ns != source_before.st_mtime_ns
            ):
                raise ValueError("Raw source changed or copy size did not match the registered recording")

            source_sha256 = source_digest.hexdigest()
            self.report_job_progress(job_id, 97, "Copy complete; verifying local SHA-256 checksum")
            staged_sha256 = self.sha256_file(temporary)
            if staged_sha256 != source_sha256 or temporary.stat().st_size != expected_size:
                raise ValueError("Local staging checksum verification failed")

            os.replace(temporary, destination)
            return {
                "path": destination.relative_to(self.scratch_dir).as_posix(),
                "sha256": source_sha256,
                "size_bytes": expected_size,
            }
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def request_stage3_vision(
        self,
        job_id: str,
        operation: str,
        prompt: str,
        images: list[str],
    ) -> dict[str, Any]:
        response = self.request(
            "POST",
            "/api/worker/vision",
            timeout=180,
            json={
                "job_id": job_id,
                "worker_id": self.worker_id,
                "operation": operation,
                "prompt": prompt,
                "images": images,
            },
        )
        result = response.json()
        if not isinstance(result, dict) or not isinstance(result.get("result"), dict):
            raise ValueError("Server returned an invalid Stage 3 vision response")
        return result

    def analyze_staged_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        relative_text = str(job.get("staged_path", "")).replace("\\", "/")
        relative = PurePosixPath(relative_text)
        if (
            not relative.parts
            or relative.is_absolute()
            or any(part in ("", ".", "..") for part in relative.parts)
        ):
            raise ValueError("Server returned an unsafe staged media path")

        scratch_root = self.scratch_dir.resolve()
        staged_path = scratch_root.joinpath(*relative.parts).resolve(strict=True)
        try:
            staged_path.relative_to(scratch_root)
        except ValueError as exc:
            raise ValueError("Staged media resolves outside the worker scratch directory") from exc
        if not staged_path.is_file():
            raise ValueError("Staged media is not a regular file")
        if staged_path.stat().st_size != int(job["source_size"]):
            raise ValueError("Staged media size no longer matches the verified source")

        expected_digest = str(job.get("source_sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
            raise ValueError("Staged job has no valid source SHA-256 digest")
        actual_digest = self.sha256_file(staged_path)
        if actual_digest != expected_digest:
            raise ValueError("Staged media checksum changed after staging")

        self.report_job_progress(
            job_id, 3, "Verified local staged media; beginning gameplay analysis",
            status="analyzing",
        )

        def report_progress(percent: int, message: str) -> None:
            self.report_job_progress(
                job_id, max(1, min(99, percent)), message, status="analyzing"
            )

        stage3_provider = str(job.get("stage3_vision_provider") or "local").strip().lower()
        if stage3_provider not in {"local", "openrouter"}:
            stage3_provider = "local"
        vision_request = None
        if stage3_provider == "openrouter":
            vision_request = lambda operation, prompt, images: self.request_stage3_vision(
                job_id, operation, prompt, images
            )
        LOG.info("Starting Stage 3 gameplay vision with provider=%s for job %s", stage3_provider, job_id)
        report = analyze_video(
            staged_path,
            game_profile=str(job.get("game_profile") or "auto"),
            progress=report_progress,
            stage3_vision_provider=stage3_provider,
            vision_request=vision_request,
        )
        candidate_count = int(report.get("candidate_count", 0))
        pov_intelligence = report.get("pov_intelligence", {})
        if (
            stage3_provider == "openrouter"
            and candidate_count > 0
            and isinstance(pov_intelligence, dict)
            and pov_intelligence.get("status") == "unavailable"
            and int(pov_intelligence.get("evaluated_count") or 0) == 0
        ):
            detail = str(pov_intelligence.get("error") or "No candidate was successfully evaluated.")
            raise RuntimeError(
                "OpenRouter Stage 3 vision could not evaluate any candidates; "
                f"analysis was not marked complete. {detail[:240]}"
            )
        self.report_job_progress(
            job_id,
            100,
            f"Gameplay analysis finished; {candidate_count} highlight candidate(s) generated",
            status="analyzed",
            analysis_report=report,
        )
        LOG.info(
            "Analyzed job %s (%s candidates, profile=%s)",
            job_id,
            candidate_count,
            report.get("game_profile_resolved", "unknown"),
        )

    def process_one_job(self) -> None:
        response = self.request(
            "POST",
            "/api/jobs/claim",
            json={"worker_id": self.worker_id},
        ).json()
        job = response.get("job")
        if not job:
            return

        job_id = str(job["id"])
        if job.get("status") == "analyzing":
            LOG.info("Claimed analysis job %s: %s", job_id, job.get("source_path"))
            try:
                self.analyze_staged_job(job)
            except Exception as exc:
                message = f"Gameplay analysis failed: {type(exc).__name__}: {exc}"[:500]
                LOG.exception("Gameplay analysis failed for job %s", job_id)
                try:
                    self.report_job_progress(job_id, 0, message, status="failed")
                except requests.RequestException:
                    LOG.exception("Could not report analysis failure for job %s", job_id)
            return

        LOG.info("Claimed staging job %s: %s", job_id, job.get("source_path"))
        try:
            staged = self.stage_job(job)
            self.report_job_progress(
                job_id,
                100,
                "Source copied to local SSD and SHA-256 verified; ready for gameplay analysis",
                status="staged",
                staged_path=staged["path"],
                source_sha256=staged["sha256"],
            )
            LOG.info(
                "Staged job %s (%s bytes, sha256=%s)",
                job_id,
                staged["size_bytes"],
                staged["sha256"],
            )
        except Exception as exc:
            message = f"Local staging failed: {type(exc).__name__}: {exc}"[:500]
            LOG.exception("Local staging failed for job %s", job_id)
            try:
                self.report_job_progress(job_id, 0, message, status="failed")
            except requests.RequestException:
                LOG.exception("Could not report staging failure for job %s", job_id)

    def _remove_owned_path(self, path: Path, root: Path) -> None:
        """Remove one worker-owned path only when it resolves beneath its designated root."""
        root_resolved = root.resolve(strict=True)
        if path.is_symlink():
            resolved = path.resolve(strict=False)
            try:
                resolved.relative_to(root_resolved)
            except ValueError as exc:
                raise ValueError("Refusing to remove a scratch symlink that resolves outside its root") from exc
            path.unlink(missing_ok=True)
            return
        resolved = path.resolve(strict=False)
        try:
            resolved.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("Refusing to remove a path outside its designated root") from exc
        if resolved.is_dir():
            shutil.rmtree(resolved)
        elif resolved.exists():
            resolved.unlink()

    def process_one_deletion(self) -> None:
        response = self.request(
            "POST",
            "/api/deletions/claim",
            json={"worker_id": self.worker_id},
        ).json()
        deletion = response.get("deletion")
        if not deletion:
            return

        deletion_id = str(deletion.get("id", ""))
        job_id = str(deletion.get("job_id", ""))
        try:
            if not re.fullmatch(r"[0-9a-f]{32}", deletion_id):
                raise ValueError("Server returned an invalid deletion identifier")
            if not re.fullmatch(r"[0-9a-f]{24}", job_id):
                raise ValueError("Server returned an invalid deletion job identifier")

            relative_text = str(deletion.get("source_path", "")).replace("\\", "/")
            relative = PurePosixPath(relative_text)
            if (
                not relative.parts
                or relative.is_absolute()
                or any(part in ("", ".", "..") for part in relative.parts)
                or relative.parts[0].endswith(":")
            ):
                raise ValueError("Server returned an unsafe raw source path")

            raw_root = self.raw_delete_dir.resolve(strict=True)
            if not raw_root.is_dir():
                raise ValueError("Dedicated writable raw-delete mount is unavailable")
            raw_source = raw_root.joinpath(*relative.parts)
            resolved_source = raw_source.resolve(strict=False)
            try:
                resolved_source.relative_to(raw_root)
            except ValueError as exc:
                raise ValueError("Raw source resolves outside the dedicated raw-delete mount") from exc
            if raw_source.is_symlink():
                raise ValueError("Refusing to delete a raw source symlink")
            if raw_source.exists():
                if not raw_source.is_file():
                    raise ValueError("Raw source is not a regular file; refusing deletion")
                source_stat = raw_source.stat()
                if (
                    source_stat.st_size != int(deletion.get("source_size", -1))
                    or source_stat.st_mtime_ns != int(deletion.get("source_mtime_ns", -1))
                ):
                    raise ValueError("Raw source changed since registration; refusing to delete the changed file")
                raw_source.unlink()

            # Remove only this job's SSD staging directory.
            self._remove_owned_path(self.scratch_dir / "jobs" / job_id, self.scratch_dir)

            preview_ids = deletion.get("preview_ids") or []
            if not isinstance(preview_ids, list):
                raise ValueError("Server returned invalid preview cleanup identifiers")
            preview_root = self.scratch_dir / "previews"
            for preview_id in preview_ids:
                preview_id = str(preview_id)
                if not re.fullmatch(r"[0-9a-f]{32}", preview_id):
                    raise ValueError("Server returned an invalid preview cleanup identifier")
                self._remove_owned_path(preview_root / f"{preview_id}.mp4", self.scratch_dir)

            render_ids = deletion.get("render_ids") or []
            if not isinstance(render_ids, list):
                raise ValueError("Server returned invalid render cleanup identifiers")
            for render_id in render_ids:
                render_id = str(render_id)
                if not re.fullmatch(r"[0-9a-f]{32}", render_id):
                    raise ValueError("Server returned an invalid render cleanup identifier")
                self._remove_owned_path(self.scratch_dir / "renders" / render_id, self.scratch_dir)
                staging_root = self.output_dir / ".playframe-staging"
                self._remove_owned_path(staging_root / render_id, self.output_dir)
                try:
                    staging_root.rmdir()
                except OSError:
                    # Other render staging directories may still be present.
                    pass

            self.registered.discard(relative.as_posix())
            self.observed.pop(relative.as_posix(), None)
            self.request(
                "POST",
                f"/api/deletions/{deletion_id}/complete",
                json={"worker_id": self.worker_id},
            )
            LOG.info(
                "Deleted failed Playframe job %s, raw source %s and owned temporary files",
                job_id,
                relative.as_posix(),
            )
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"[:500]
            LOG.exception("Cleanup failed for Playframe job %s", job_id or "unknown")
            try:
                self.request(
                    "POST",
                    f"/api/deletions/{deletion_id}/fail",
                    json={"worker_id": self.worker_id, "error": message},
                )
            except requests.RequestException:
                LOG.exception("Could not report cleanup failure for job %s", job_id or "unknown")

    def build_preview_file(self, preview: dict[str, Any]) -> Path:
        preview_id = str(preview.get("id", ""))
        if len(preview_id) != 32 or any(ch not in "0123456789abcdef" for ch in preview_id):
            raise ValueError("Server returned an invalid preview identifier")

        job_id = str(preview.get("job_id", ""))
        if not re.fullmatch(r"[0-9a-f]{24}", job_id):
            raise ValueError("Server returned an invalid preview job identifier")

        relative_text = str(preview.get("staged_path", "")).replace("\\", "/")
        relative = PurePosixPath(relative_text)
        if (
            not relative.parts
            or relative.is_absolute()
            or relative.parts[0] != "jobs"
            or len(relative.parts) < 3
            or relative.parts[1] != job_id
            or any(part in ("", ".", "..") for part in relative.parts)
        ):
            raise ValueError("Server returned an unsafe staged preview path")

        scratch_root = self.scratch_dir.resolve()
        staged_path = scratch_root.joinpath(*relative.parts).resolve(strict=True)
        try:
            staged_path.relative_to(scratch_root)
        except ValueError as exc:
            raise ValueError("Staged preview source resolves outside worker scratch") from exc
        if not staged_path.is_file() or staged_path.stat().st_size != int(preview.get("source_size", -1)):
            raise ValueError("Staged preview source is missing or no longer matches its verified size")

        start = float(preview.get("source_start_seconds", -1))
        end = float(preview.get("source_end_seconds", -1))
        duration = end - start
        if start < 0 or duration < 4 or duration > 18:
            raise ValueError("Preview time range is outside the permitted 4–18 second window")

        output_dir = self.scratch_dir / "previews"
        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / f"{preview_id}.mp4"
        output.unlink(missing_ok=True)
        command = [
            os.getenv("FFMPEG", "ffmpeg"),
            "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{start:.3f}",
            "-i", str(staged_path),
            "-t", f"{duration:.3f}",
            "-map", "0:v:0",
            "-map", "0:a?",
            "-vf", "scale=640:640:force_original_aspect_ratio=decrease",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "30",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "96k",
            "-movflags", "+faststart",
            "-f", "mp4",
            str(output),
        ]
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
        if not output.is_file() or output.stat().st_size < 16:
            raise ValueError("FFmpeg did not produce a playable preview")
        if output.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("Generated preview exceeds the 16 MiB upload limit")
        return output

    def process_one_preview(self) -> None:
        response = self.request(
            "POST",
            "/api/previews/claim",
            json={"worker_id": self.worker_id},
        ).json()
        preview = response.get("preview")
        if not preview:
            return

        preview_id = str(preview.get("id", ""))
        output: Path | None = None
        try:
            LOG.info(
                "Preparing source preview %s for job %s candidate %s",
                preview_id,
                preview.get("job_id"),
                preview.get("candidate_id"),
            )
            output = self.build_preview_file(preview)
            with output.open("rb") as handle:
                self.request(
                    "POST",
                    f"/api/previews/{preview_id}/complete",
                    params={"worker_id": self.worker_id},
                    data=handle,
                    headers={"Content-Type": "video/mp4"},
                    timeout=90,
                )
            LOG.info("Source preview %s is ready", preview_id)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"[:500]
            LOG.exception("Source preview %s failed", preview_id)
            try:
                self.request(
                    "POST",
                    f"/api/previews/{preview_id}/fail",
                    json={"worker_id": self.worker_id, "error": message},
                )
            except requests.RequestException:
                LOG.exception("Could not report preview failure for %s", preview_id)
        finally:
            if output is not None:
                output.unlink(missing_ok=True)


    def process_one_render(self) -> None:
        # Refuse to claim final work unless the shared output bind mount is present.
        # This prevents a successful render from being written into disposable container storage.
        if (
            not self.output_dir.is_dir()
            or not os.path.ismount(self.output_dir)
            or not os.access(self.output_dir, os.W_OK)
        ):
            return

        response = self.request(
            "POST",
            "/api/renders/claim",
            json={"worker_id": self.worker_id},
        ).json()
        render = response.get("render")
        if not render:
            return

        render_id = str(render.get("id", ""))
        job_id = str(render.get("job_id", ""))
        output_folder = str(render.get("output_folder_name", ""))
        staging_dir = self.output_dir / ".playframe-staging" / render_id
        final_dir = self.output_dir / output_folder
        promoted_file: Path | None = None
        try:
            export_version = int(render.get("export_version") or 0)
            safe_folder = PurePosixPath(output_folder)
            if (
                not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", output_folder)
                or safe_folder.is_absolute()
                or len(safe_folder.parts) != 1
                or output_folder in {"", ".", ".."}
                or export_version < 1
            ):
                raise RenderError("Server supplied an unsafe or incomplete export destination")
            LOG.info("Claimed approved render %s for job %s", render_id, job_id)

            def report_progress(percent: int, message: str) -> None:
                self.request(
                    "POST",
                    f"/api/renders/{render_id}/progress",
                    json={
                        "worker_id": self.worker_id,
                        "progress": max(1, min(95, float(percent))),
                        "message": message[:500],
                    },
                )

            rendered = build_render_file(
                render,
                self.scratch_dir,
                ffmpeg=os.getenv("FFMPEG", "ffmpeg"),
                ffprobe=os.getenv("FFPROBE", "ffprobe"),
                prefer_nvenc=bool(self.capabilities().get("nvenc_available")),
                progress=report_progress,
                music_dir=self.music_dir,
            )

            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            export_name = f"export-v{export_version:02d}-{rendered['resolution']}.mp4"
            staged_export = staging_dir / export_name
            shutil.copy2(rendered["path"], staged_export)
            copied_size = staged_export.stat().st_size
            copied_sha256 = sha256_file(staged_export)
            if copied_size != rendered["size_bytes"] or copied_sha256 != rendered["sha256"]:
                raise RenderError("Shared output staging copy failed size or SHA-256 verification")

            relative_output = PurePosixPath(output_folder) / staged_export.name
            manifest = {
                "output_file": relative_output.as_posix(),
                "size_bytes": copied_size,
                "sha256": copied_sha256,
                "duration_seconds": rendered["duration_seconds"],
                "width": rendered["width"],
                "height": rendered["height"],
                "codec": rendered["codec"],
                "platforms": rendered["platforms"],
            }
            self.request(
                "POST",
                f"/api/renders/{render_id}/prepared",
                json={"worker_id": self.worker_id, "manifest": manifest},
            )

            final_dir.mkdir(parents=True, exist_ok=True)
            final_file = final_dir / staged_export.name
            final_file.unlink(missing_ok=True)
            os.replace(staged_export, final_file)
            promoted_file = final_file
            staging_dir.rmdir()

            self.request(
                "POST",
                f"/api/renders/{render_id}/finalize",
                json={"worker_id": self.worker_id},
            )
            LOG.info(
                "Render %s completed: %s (%s bytes, sha256=%s)",
                render_id,
                relative_output.as_posix(),
                copied_size,
                copied_sha256,
            )
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"[:500]
            LOG.exception("Approved render %s failed", render_id)
            if promoted_file is not None:
                promoted_file.unlink(missing_ok=True)
                try:
                    final_dir.rmdir()
                except OSError:
                    pass
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            try:
                self.request(
                    "POST",
                    f"/api/renders/{render_id}/fail",
                    json={"worker_id": self.worker_id, "error": message},
                )
            except requests.RequestException:
                LOG.exception("Could not report render failure for %s", render_id)
        finally:
            local_work = self.scratch_dir / "renders" / render_id
            if local_work.exists():
                shutil.rmtree(local_work, ignore_errors=True)
            staging_root = self.output_dir / ".playframe-staging"
            try:
                staging_root.rmdir()
            except OSError:
                # Another in-flight render may still own a staging directory.
                pass


    def process_one_publish(self) -> None:
        # The worker is the only machine with the shared output mount. Keep
        # platform uploads on this host rather than copying masters to the server.
        if (
            not self.output_dir.is_dir()
            or not os.path.ismount(self.output_dir)
            or not os.access(self.output_dir, os.R_OK)
        ):
            return

        response = self.request(
            "POST",
            "/api/publishing/claim",
            json={"worker_id": self.worker_id},
            timeout=60,
        ).json()
        publish = response.get("publish")
        if not publish:
            return

        publish_id = str(publish.get("id") or "")
        access_token = str(publish.get("access_token") or "")
        if not publish_id or not access_token:
            LOG.error("Publishing claim returned an incomplete task")
            return
        try:
            if publish.get("mode") == "poll":
                video_id = str(publish.get("video_id") or "")
                if not video_id:
                    raise YouTubeUploadError("YouTube processing task has no video ID")
                status = get_video_processing_status(access_token, video_id)
                processing_status = status["processing_status"]
                message = (
                    "YouTube finished processing the Short"
                    if processing_status == "succeeded"
                    else "YouTube processing failed"
                    if processing_status in {"failed", "terminated"}
                    else "YouTube is still processing the uploaded Short"
                )
                self.request(
                    "POST",
                    f"/api/publishing/{publish_id}/status",
                    json={
                        "worker_id": self.worker_id,
                        "processing_status": processing_status,
                        "privacy_status": status.get("privacy_status", ""),
                        "message": message,
                    },
                )
                LOG.info(
                    "YouTube publishing task %s: %s",
                    publish_id,
                    processing_status,
                )
                return

            relative_text = str(publish.get("output_file") or "").replace("\\", "/")
            relative = PurePosixPath(relative_text)
            if (
                not relative.parts
                or relative.is_absolute()
                or any(part in ("", ".", "..") for part in relative.parts)
                or relative.parts[0].endswith(":")
            ):
                raise YouTubeUploadError("Server supplied an unsafe YouTube export path")
            output_root = self.output_dir.resolve()
            output_path = output_root.joinpath(*relative.parts).resolve(strict=True)
            try:
                output_path.relative_to(output_root)
            except ValueError as exc:
                raise YouTubeUploadError("YouTube export resolves outside the shared output folder") from exc
            if not output_path.is_file():
                raise YouTubeUploadError("Verified YouTube export file is missing")
            expected_size = int(publish.get("size_bytes") or 0)
            expected_sha256 = str(publish.get("sha256") or "").lower()
            if output_path.stat().st_size != expected_size or sha256_file(output_path) != expected_sha256:
                raise YouTubeUploadError("Shared output file no longer matches the verified export manifest")

            metadata = {
                "snippet": {
                    "title": str(publish.get("title") or "Gameplay highlights")[:100],
                    "description": str(publish.get("description") or "#Shorts")[:5000],
                    "categoryId": "20",
                },
                "status": {
                    "privacyStatus": str(publish.get("privacy_status") or "private"),
                },
            }

            def save_session(session_url: str) -> None:
                self.request(
                    "POST",
                    f"/api/publishing/{publish_id}/session",
                    json={"worker_id": self.worker_id, "session_url": session_url},
                )

            def report_progress(percent: int, message: str) -> None:
                self.request(
                    "POST",
                    f"/api/publishing/{publish_id}/progress",
                    json={
                        "worker_id": self.worker_id,
                        "progress": max(0, min(99, float(percent))),
                        "message": message[:500],
                    },
                )

            result = upload_video_resumable(
                file_path=output_path,
                access_token=access_token,
                metadata=metadata,
                session_url=publish.get("upload_session_url"),
                on_session=save_session,
                on_progress=report_progress,
            )
            video_id = str(result.get("id") or "")
            if not video_id:
                raise YouTubeUploadError("YouTube upload completed without a video ID")
            self.request(
                "POST",
                f"/api/publishing/{publish_id}/uploaded",
                json={"worker_id": self.worker_id, "video_id": video_id},
            )
            LOG.info("YouTube upload %s completed transfer; processing is pending", publish_id)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"[:500]
            LOG.exception("YouTube publishing task %s failed", publish_id)
            try:
                self.request(
                    "POST",
                    f"/api/publishing/{publish_id}/fail",
                    json={"worker_id": self.worker_id, "error": message},
                )
            except requests.RequestException:
                LOG.exception("Could not report YouTube publish failure for %s", publish_id)


    def sync_music_library(self) -> None:
        if not self.music_dir.is_dir() or not os.path.ismount(self.music_dir):
            LOG.warning("Music library mount is unavailable at %s; catalog sync skipped", self.music_dir)
            return
        discovered = build_music_catalog(
            self.music_dir,
            self.scratch_dir,
            ffmpeg=os.getenv("FFMPEG", "ffmpeg"),
        )
        tracks = []
        previews: dict[str, dict[str, Any]] = {}
        for item in discovered:
            track = {key: value for key, value in item.items() if key != "preview_path"}
            tracks.append(track)
            if item.get("preview_path") and item.get("preview_sha256"):
                previews[item["track_id"]] = item

        response = self.request(
            "POST",
            "/api/music/catalog",
            json={
                "worker_id": self.worker_id,
                "library_folder": str(self.music_dir),
                "tracks": tracks,
            },
            timeout=60,
        ).json()
        for track_id in response.get("preview_uploads_needed", []):
            preview = previews.get(track_id)
            if not preview:
                continue
            preview_path = Path(preview["preview_path"])
            try:
                with preview_path.open("rb") as handle:
                    self.request(
                        "POST",
                        f"/api/music/{track_id}/preview",
                        data=handle,
                        headers={
                            "Content-Type": "audio/mpeg",
                            "X-Preview-SHA256": preview["preview_sha256"],
                        },
                        timeout=90,
                    )
            except (OSError, requests.RequestException):
                LOG.exception("Could not upload music preview for track %s", track_id)
        LOG.info(
            "Music library synchronized: %s tracks (%s with declared rights)",
            len(tracks),
            sum(1 for track in tracks if track.get("rights_verified")),
        )

    def advance_autonomous_workflow(self) -> None:
        try:
            result = self.request(
                "POST",
                "/api/autonomous/advance",
                json={"worker_id": self.worker_id},
                timeout=180,
            ).json()
            status = str(result.get("status", "unknown"))
            if status == "failed":
                LOG.error(
                    "Autonomous workflow failed for job %s: %s",
                    result.get("job_id", "unknown"),
                    result.get("error") or result.get("message") or "No failure detail returned",
                )
            elif status not in {"idle", "disabled"}:
                LOG.info("Autonomous workflow: %s", result.get("message") or status)
        except requests.RequestException as exc:
            LOG.warning("Could not advance autonomous workflow: %s", exc)

    def run(self) -> None:
        if not self.token:
            raise RuntimeError("PLAYFRAME_WORKER_TOKEN is required")
        self.raw_dir = self.raw_dir.resolve()
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        LOG.info("Worker %s watching %s", self.worker_name, self.raw_dir)
        while True:
            try:
                self.heartbeat()
                self.process_one_deletion()
                self.scan()
                self.sync_music_library()
                self.process_one_render()
                self.process_one_preview()
                self.process_one_publish()
                self.process_one_job()
                self.process_one_preview()
                self.advance_autonomous_workflow()
            except requests.RequestException as exc:
                LOG.warning("Control plane unavailable: %s", exc)
            time.sleep(self.scan_interval)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    Worker().run()


if __name__ == "__main__":
    main()
