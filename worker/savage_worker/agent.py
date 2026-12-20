from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import requests

LOG = logging.getLogger("savage-worker")
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
AGENT_VERSION = "0.1.0"


class Worker:
    def __init__(self) -> None:
        self.api_url = os.getenv("SAVAGE_API_URL", "http://127.0.0.1:8100").rstrip("/")
        self.token = os.getenv("SAVAGE_WORKER_TOKEN", "")
        self.raw_dir = Path(os.getenv("SAVAGE_RAW_DIR", "./media/raw")).expanduser()
        self.scratch_dir = Path(os.getenv("SAVAGE_SCRATCH_DIR", "./scratch")).expanduser()
        self.scan_interval = max(10, int(os.getenv("SAVAGE_SCAN_INTERVAL", "30")))
        self.stability_seconds = max(10, int(os.getenv("SAVAGE_STABILITY_SECONDS", "45")))
        self.worker_name = os.getenv("SAVAGE_WORKER_NAME", socket.gethostname() + "-renderer")
        identity = f"{self.worker_name}:{socket.gethostname()}"
        self.worker_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, identity))
        self.session = requests.Session()
        if self.token:
            self.session.headers.update({"Authorization": f"Bearer {self.token}"})
        self.session.headers.update({"User-Agent": f"SavageEditor-Worker/{AGENT_VERSION}"})
        self.observed: dict[str, tuple[int, int, float]] = {}
        self.registered: set[str] = set()
        self.scan_count = 0

    def request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        response = self.session.request(method, self.api_url + path, timeout=15, **kwargs)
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
        return {
            "agent_version": AGENT_VERSION,
            "platform": platform.platform(),
            "architecture": platform.machine(),
            "ffmpeg_version": ffmpeg_version,
            "ffprobe_available": ffprobe_available,
            "nvenc_available": nvenc_available,
            "scratch_path": str(self.scratch_dir),
            "scratch_free_bytes": usage.free,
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
            return
        now = time.monotonic()
        for path in self.raw_dir.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            try:
                stat = path.stat()
                relative = path.relative_to(self.raw_dir).as_posix()
            except (OSError, ValueError):
                continue
            self.scan_count += 1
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

    def run(self) -> None:
        if not self.token:
            raise RuntimeError("SAVAGE_WORKER_TOKEN is required")
        self.raw_dir = self.raw_dir.resolve()
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        LOG.info("Worker %s watching %s", self.worker_name, self.raw_dir)
        while True:
            try:
                self.scan()
                self.heartbeat()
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
