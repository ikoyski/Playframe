from __future__ import annotations

import base64
import hashlib
import secrets
import json
import logging
import math
import os
import re
import sqlite3
import threading
import uuid
from urllib.request import Request as UrlRequest, urlopen
from urllib.parse import urlencode
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from .auth import AppAuthGate, SESSION_COOKIE_NAME, get_client_key, is_same_origin
from .creative_director import CreativeDirectorError, PLAN_SCHEMA_VERSION, generate_edit_plan
from .vision_provider import OpenRouterVisionError, evaluate_openrouter_vision
from .publishing import (
    PublishingConfigurationError,
    PublishingProviderError,
    decrypt_secret,
    encrypt_secret,
    exchange_google_code,
    get_google_channel_title,
    publishing_encryption_configured,
    refresh_google_access_token,
    youtube_oauth_configured,
)
from pydantic import BaseModel, Field

APP_ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("PLAYFRAME_DATABASE_PATH", "/data/playframe.db"))
PREVIEW_ROOT = Path(os.getenv("PLAYFRAME_PREVIEW_DIR", str(DB_PATH.parent / "previews")))
MAX_PREVIEW_BYTES = 16 * 1024 * 1024
WORKER_TOKEN = os.getenv("PLAYFRAME_WORKER_TOKEN", "")
RAW_FOLDER = os.getenv(
    "PLAYFRAME_RAW_FOLDER",
    r"\\shared-pve.local\shared\gameplay-channel\raw",
)
OUTPUT_FOLDER = os.getenv(
    "PLAYFRAME_OUTPUT_FOLDER",
    r"\\shared-pve.local\shared\gameplay-channel\output",
)
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/auto")
OPENROUTER_VISION_MODEL = os.getenv("OPENROUTER_VISION_MODEL", "deepseek/deepseek-v4.1-flash-1214")
STAGE3_VISION_CACHE_TTL_DAYS = 30
STAGE3_VISION_CACHE_MAX_ENTRIES = 2000
JOB_LEASE_SECONDS = max(60, min(int(os.getenv("PLAYFRAME_JOB_LEASE_SECONDS", "900")), 3600))
RENDER_LEASE_SECONDS = max(300, min(int(os.getenv("PLAYFRAME_RENDER_LEASE_SECONDS", "1800")), 3600))
RENDERING_ENABLED = os.getenv("PLAYFRAME_RENDERING_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
MAX_RENDER_BYTES = 2 * 1024 * 1024 * 1024

DEFAULT_SETTINGS: dict[str, Any] = {
    "raw_folder": RAW_FOLDER,
    "output_folder": OUTPUT_FOLDER,
    "default_game_profile": "auto",
    "stage3_vision_provider": "local",
    "target_duration": "60",
    "render_quality": "1080x1920",
    "max_parallel_jobs": 1,
    "output_profiles": ["tiktok", "youtube_shorts"],
    "production_mode": "assisted",
    "music_enabled": True,
    "music_library_folder": "/mnt/shared-pve/gameplay-channel/music",
    "music_selection_count": 3,
    "youtube_auto_upload": False,
    "youtube_privacy_status": "private",
}

app = FastAPI(
    title="Playframe",
    version="0.1.0",
    docs_url=None,
    redoc_url=None,
)

auth_gate = AppAuthGate()
LOG = logging.getLogger("playframe")
JARVIS_NOTIFICATION_MAX_ATTEMPTS = 12
JARVIS_NOTIFICATION_DISPATCH_STOP = threading.Event()
JARVIS_NOTIFICATION_DISPATCH_THREAD: threading.Thread | None = None
WORKER_ONLY_ENDPOINTS = {
    ("POST", "/api/workers/heartbeat"),
    ("POST", "/api/jobs"),
    ("POST", "/api/jobs/claim"),
    ("POST", "/api/deletions/claim"),
    ("POST", "/api/worker/vision"),
    ("POST", "/api/previews/claim"),
    ("POST", "/api/renders/claim"),
    ("POST", "/api/music/catalog"),
    ("POST", "/api/autonomous/advance"),
    ("POST", "/api/publishing/claim"),
}


@app.middleware("http")
async def application_auth_middleware(request: Request, call_next):
    method = request.method.upper()
    path = request.url.path

    # Machine endpoints keep their independent Bearer-token authentication.
    path_parts = path.strip("/").split("/")
    is_worker_progress = (
        method == "POST"
        and len(path_parts) == 4
        and path_parts[0] == "api"
        and path_parts[1] == "jobs"
        and path_parts[2]
        and path_parts[3] == "progress"
    )
    is_worker_preview_update = (
        method == "POST"
        and len(path_parts) == 4
        and path_parts[0] == "api"
        and path_parts[1] == "previews"
        and path_parts[2]
        and path_parts[3] in {"complete", "fail"}
    )
    is_worker_render_update = (
        method == "POST"
        and len(path_parts) == 4
        and path_parts[0] == "api"
        and path_parts[1] == "renders"
        and path_parts[2]
        and path_parts[3] in {"progress", "prepared", "finalize", "fail"}
    )
    is_worker_music_preview_upload = (
        method == "POST"
        and len(path_parts) == 4
        and path_parts[0] == "api"
        and path_parts[1] == "music"
        and re.fullmatch(r"[0-9a-f]{32}", path_parts[2]) is not None
        and path_parts[3] == "preview"
    )
    is_worker_publish_update = (
        method == "POST"
        and len(path_parts) == 4
        and path_parts[0] == "api"
        and path_parts[1] == "publishing"
        and re.fullmatch(r"[0-9a-f]{32}", path_parts[2]) is not None
        and path_parts[3] in {"progress", "session", "uploaded", "status", "fail"}
    )
    is_worker_deletion_update = (
        method == "POST"
        and len(path_parts) == 4
        and path_parts[0] == "api"
        and path_parts[1] == "deletions"
        and re.fullmatch(r"[0-9a-f]{32}", path_parts[2]) is not None
        and path_parts[3] in {"complete", "fail"}
    )
    if (method, path) in WORKER_ONLY_ENDPOINTS or is_worker_progress or is_worker_preview_update or is_worker_render_update or is_worker_music_preview_upload or is_worker_publish_update or is_worker_deletion_update:
        return await call_next(request)
    if (method, path) == ("GET", "/api/health"):
        return await call_next(request)
    if (method, path) in {("GET", "/login"), ("GET", "/favicon.svg")}:
        return await call_next(request)
    if (method, path) == ("POST", "/api/auth/login"):
        if not is_same_origin(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"detail": "Cross-origin login is not allowed."}, status_code=403)
        return await call_next(request)

    if not auth_gate.enabled:
        return await call_next(request)

    if not auth_gate.is_valid_session(request.cookies.get(SESSION_COOKIE_NAME)):
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Authentication required."}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    if method not in {"GET", "HEAD", "OPTIONS"} and not is_same_origin(
        request.headers.get("origin"), request.headers.get("host")
    ):
        return JSONResponse({"detail": "Cross-origin request is not allowed."}, status_code=403)

    response = await call_next(request)
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection



def _remove_source_preview_files(preview_ids: list[str]) -> None:
    """Remove gameplay review proxies without touching persistent music previews."""
    for preview_id in set(preview_ids):
        if not re.fullmatch(r"[0-9a-f]{32}", preview_id):
            continue
        path = PREVIEW_ROOT / f"{preview_id}.mp4"
        try:
            path.unlink(missing_ok=True)
        except OSError:
            LOG.warning("Could not remove expired source preview %s", path, exc_info=True)


def cleanup_orphaned_source_preview_files() -> None:
    """Delete unreferenced gameplay MP4 proxies left by interrupted cleanup."""
    if not PREVIEW_ROOT.is_dir():
        return
    with connect_db() as db:
        ready_ids = {
            row["id"]
            for row in db.execute(
                "SELECT id FROM preview_requests WHERE status='ready'"
            ).fetchall()
        }

    for path in PREVIEW_ROOT.glob("*.mp4"):
        if path.stem in ready_ids:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            LOG.warning("Could not remove orphaned source preview %s", path, exc_info=True)

    for path in PREVIEW_ROOT.glob("*.mp4.part"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            LOG.warning("Could not remove incomplete source preview upload %s", path, exc_info=True)


def initialize_database() -> None:
    with connect_db() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                source_size INTEGER NOT NULL,
                source_mtime_ns INTEGER NOT NULL,
                source_fingerprint TEXT NOT NULL UNIQUE,
                game_profile TEXT NOT NULL DEFAULT 'auto',
                status TEXT NOT NULL DEFAULT 'queued',
                progress REAL NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT 'Discovered; waiting for worker execution milestone',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                claimed_by TEXT,
                lease_expires_at TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                staged_path TEXT,
                source_sha256 TEXT
            );

            CREATE TABLE IF NOT EXISTS job_deletion_requests (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL UNIQUE,
                source_path TEXT NOT NULL,
                source_size INTEGER NOT NULL,
                source_mtime_ns INTEGER NOT NULL,
                preview_ids_json TEXT NOT NULL DEFAULT '[]',
                render_ids_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'queued',
                claimed_by TEXT,
                lease_expires_at TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_job_deletions_queue
                ON job_deletion_requests(status, lease_expires_at, created_at);

            CREATE TABLE IF NOT EXISTS workers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                hostname TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'online',
                capabilities_json TEXT NOT NULL DEFAULT '{}',
                scan_count INTEGER NOT NULL DEFAULT 0,
                last_seen TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS stage3_vision_cache (
                cache_key TEXT PRIMARY KEY,
                result_json TEXT NOT NULL,
                model TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_stage3_vision_cache_created
                ON stage3_vision_cache(created_at);

            CREATE TABLE IF NOT EXISTS preview_requests (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                candidate_id TEXT NOT NULL,
                source_start_seconds REAL NOT NULL,
                source_end_seconds REAL NOT NULL,
                plan_updated_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                claimed_by TEXT,
                lease_expires_at TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_preview_requests_queue
                ON preview_requests(status, created_at);

            CREATE TABLE IF NOT EXISTS render_requests (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                plan_updated_at TEXT NOT NULL,
                approved_at TEXT NOT NULL,
                approval_source TEXT NOT NULL DEFAULT 'human',
                plan_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                claimed_by TEXT,
                lease_expires_at TEXT,
                progress REAL NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT 'Queued after human approval',
                output_manifest_json TEXT,
                export_version INTEGER,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_render_requests_queue
                ON render_requests(status, created_at);

            CREATE TABLE IF NOT EXISTS notification_outbox (
                event_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_notification_outbox_due
                ON notification_outbox(status, next_attempt_at);

            CREATE TABLE IF NOT EXISTS music_tracks (
                track_id TEXT PRIMARY KEY,
                worker_id TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                metadata_json TEXT NOT NULL,
                rights_verified INTEGER NOT NULL DEFAULT 0,
                eligible INTEGER NOT NULL DEFAULT 0,
                metadata_error TEXT,
                preview_sha256 TEXT,
                preview_ready INTEGER NOT NULL DEFAULT 0,
                preview_error TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_music_tracks_active
                ON music_tracks(active, eligible);
            CREATE TABLE IF NOT EXISTS platform_accounts (
                platform TEXT PRIMARY KEY,
                account_label TEXT NOT NULL,
                refresh_token_encrypted TEXT NOT NULL,
                scopes TEXT NOT NULL DEFAULT '',
                connected_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS publishing_oauth_states (
                state_hash TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                code_verifier TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS publish_requests (
                id TEXT PRIMARY KEY,
                render_id TEXT NOT NULL,
                job_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                claimed_by TEXT,
                lease_expires_at TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                progress REAL NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT 'Queued for platform upload',
                output_file TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                privacy_status TEXT NOT NULL DEFAULT 'private',
                upload_session_encrypted TEXT,
                provider_video_id TEXT,
                provider_url TEXT,
                provider_processing_status TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(render_id, platform)
            );

            CREATE INDEX IF NOT EXISTS idx_publish_requests_queue
                ON publish_requests(status, lease_expires_at, created_at);
            CREATE INDEX IF NOT EXISTS idx_publish_requests_render
                ON publish_requests(render_id, platform, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_jobs_status_created
                ON jobs(status, created_at DESC);
            """
        )
        # Migrate databases created before the execution/staging milestone.
        job_columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        migrations = {
            "claimed_by": "TEXT",
            "lease_expires_at": "TEXT",
            "attempt_count": "INTEGER NOT NULL DEFAULT 0",
            "staged_path": "TEXT",
            "source_sha256": "TEXT",
            "analysis_attempt_count": "INTEGER NOT NULL DEFAULT 0",
            "analysis_json": "TEXT",
            "analysis_updated_at": "TEXT",
            "creative_plan_json": "TEXT",
            "creative_plan_updated_at": "TEXT",
            "creative_plan_approval": "TEXT NOT NULL DEFAULT 'pending'",
            "creative_plan_reviewed_json": "TEXT NOT NULL DEFAULT '[]'",
            "creative_plan_approved_at": "TEXT",
            "creative_plan_machine_approved_at": "TEXT",
            "creative_plan_machine_decision_json": "TEXT",
            "autonomous_status": "TEXT NOT NULL DEFAULT 'idle'",
            "autonomous_attempt_count": "INTEGER NOT NULL DEFAULT 0",
            "autonomous_error": "TEXT",
            "autonomous_claimed_by": "TEXT",
            "autonomous_lease_expires_at": "TEXT",
            "autonomous_started_at": "TEXT",
        }
        for column, definition in migrations.items():
            if column not in job_columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {column} {definition}")
        render_columns = {row["name"] for row in db.execute("PRAGMA table_info(render_requests)")}
        if "approval_source" not in render_columns:
            db.execute("ALTER TABLE render_requests ADD COLUMN approval_source TEXT NOT NULL DEFAULT 'human'")
        if "export_version" not in render_columns:
            db.execute("ALTER TABLE render_requests ADD COLUMN export_version INTEGER")
        # Older databases used UNIQUE(job_id, plan_updated_at), which overwrote the
        # previous export when an operator explicitly re-rendered the same plan.
        # Rebuild only that table to preserve every existing render row and manifest.
        has_plan_unique = False
        for index in db.execute("PRAGMA index_list(render_requests)").fetchall():
            if not index["unique"]:
                continue
            index_columns = [
                item["name"]
                for item in db.execute(f"PRAGMA index_info('{index['name']}')").fetchall()
            ]
            if index_columns == ["job_id", "plan_updated_at"]:
                has_plan_unique = True
                break
        if has_plan_unique:
            db.execute("DROP INDEX IF EXISTS idx_render_requests_queue")
            db.execute("ALTER TABLE render_requests RENAME TO render_requests_legacy")
            db.execute(
                """
                CREATE TABLE render_requests (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    plan_updated_at TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    approval_source TEXT NOT NULL DEFAULT 'human',
                    plan_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    claimed_by TEXT,
                    lease_expires_at TEXT,
                    progress REAL NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT 'Queued after human approval',
                    output_manifest_json TEXT,
                    export_version INTEGER,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """
            )
            db.execute(
                """
                INSERT INTO render_requests(
                    id, job_id, plan_updated_at, approved_at, approval_source, plan_json,
                    status, claimed_by, lease_expires_at, progress, message,
                    output_manifest_json, export_version, error, created_at, updated_at, completed_at
                )
                SELECT id, job_id, plan_updated_at, approved_at, approval_source, plan_json,
                       status, claimed_by, lease_expires_at, progress, message,
                       output_manifest_json, export_version, error, created_at, updated_at, completed_at
                  FROM render_requests_legacy
                """
            )
            db.execute("DROP TABLE render_requests_legacy")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_render_requests_queue "
            "ON render_requests(status, created_at)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_render_requests_job_plan "
            "ON render_requests(job_id, plan_updated_at, created_at DESC)"
        )
        db.execute(
            """
            UPDATE jobs SET autonomous_status='pending'
             WHERE status='analyzed' AND autonomous_status='idle'
               AND creative_plan_json IS NULL
            """
        )
        # Recover deliveries interrupted by a server restart. The event ID is stable,
        # so Jarvis can deduplicate a retry if it had already accepted the event.
        db.execute(
            """
            UPDATE notification_outbox
               SET status='retry', next_attempt_at=?, updated_at=?
             WHERE status='sending'
            """,
            (utc_now(), utc_now()),
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_lease "
            "ON jobs(status, lease_expires_at, created_at)"
        )
        for key, value in DEFAULT_SETTINGS.items():
            db.execute(
                "INSERT OR IGNORE INTO settings(key, value_json) VALUES (?, ?)",
                (key, json.dumps(value)),
            )
        # Existing installs used "auto"; the new creative workflow uses a bounded target.
        db.execute(
            "UPDATE settings SET value_json=? WHERE key='target_duration' AND value_json=?",
            (json.dumps("60"), json.dumps("auto")),
        )
        # Preserve an operator's custom path, but migrate the original placeholder
        # to the selected shared music folder on existing installations.
        db.execute(
            "UPDATE settings SET value_json=? WHERE key='music_library_folder' AND value_json=?",
            (json.dumps("/mnt/shared-pve/gameplay-channel/music"), json.dumps("/media/music")),
        )
        # Repair empty legacy storage settings from the server's configured paths.
        # Keep any non-empty operator-supplied path unchanged.
        cache_expiry = (datetime.now(timezone.utc) - timedelta(days=STAGE3_VISION_CACHE_TTL_DAYS)).isoformat()
        db.execute("DELETE FROM stage3_vision_cache WHERE created_at < ?", (cache_expiry,))

        for setting_key, fallback_path in (
            ("raw_folder", RAW_FOLDER),
            ("output_folder", OUTPUT_FOLDER),
        ):
            stored = db.execute(
                "SELECT value_json FROM settings WHERE key=?", (setting_key,)
            ).fetchone()
            try:
                current_path = json.loads(stored["value_json"]) if stored else ""
            except (TypeError, json.JSONDecodeError):
                current_path = ""
            if not isinstance(current_path, str) or not current_path.strip():
                db.execute(
                    "UPDATE settings SET value_json=? WHERE key=?",
                    (json.dumps(fallback_path), setting_key),
                )


def jarvis_webhook_configured() -> bool:
    return bool(
        os.getenv("JARVIS_WEBHOOK_URL", "").strip()
        and os.getenv("JARVIS_WEBHOOK_SECRET", "").strip()
    )


def enqueue_jarvis_notification(
    *,
    event_id: str,
    status: Literal["completed", "failed"],
    title: str,
    text: str,
    job_id: str,
    render_id: str | None = None,
    output_file: str | None = None,
) -> bool:
    if not jarvis_webhook_configured():
        return False
    if not re.fullmatch(r"[A-Za-z0-9:._-]{1,160}", event_id):
        raise ValueError("Jarvis notification event ID is invalid")
    payload = {
        "event_id": event_id,
        "status": status,
        "title": title[:120],
        "text": text[:600],
        "job_id": job_id[:64],
    }
    if render_id:
        payload["render_id"] = render_id[:64]
    if output_file:
        payload["output_file"] = output_file[:512]

    now = utc_now()
    with connect_db() as db:
        db.execute(
            """
            INSERT OR IGNORE INTO notification_outbox(
                event_id, payload_json, status, attempts,
                next_attempt_at, created_at, updated_at
            ) VALUES (?, ?, 'queued', 0, ?, ?, ?)
            """,
            (event_id, json.dumps(payload, ensure_ascii=False), now, now, now),
        )
    return True


def _send_jarvis_notification(payload: dict[str, Any]) -> None:
    url = os.getenv("JARVIS_WEBHOOK_URL", "").strip()
    secret = os.getenv("JARVIS_WEBHOOK_SECRET", "").strip()
    if not url or not secret:
        raise RuntimeError("Jarvis webhook configuration is incomplete")
    request = UrlRequest(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
        },
        method="POST",
    )
    with urlopen(request, timeout=5) as response:
        status = getattr(response, "status", response.getcode())
        if status not in {200, 202}:
            raise RuntimeError(f"Jarvis returned HTTP {status}")


def dispatch_jarvis_notifications_once() -> int:
    if not jarvis_webhook_configured():
        return 0
    now = utc_now()
    claimed: list[dict[str, Any]] = []
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            """
            SELECT * FROM notification_outbox
             WHERE status IN ('queued','retry')
               AND next_attempt_at<=?
               AND attempts<?
             ORDER BY created_at ASC LIMIT 10
            """,
            (now, JARVIS_NOTIFICATION_MAX_ATTEMPTS),
        ).fetchall()
        for row in rows:
            changed = db.execute(
                """
                UPDATE notification_outbox
                   SET status='sending', attempts=attempts+1, updated_at=?
                 WHERE event_id=? AND status IN ('queued','retry')
                """,
                (now, row["event_id"]),
            )
            if changed.rowcount == 1:
                item = dict(row)
                item["attempts"] = int(row["attempts"]) + 1
                claimed.append(item)

    delivered = 0
    for item in claimed:
        try:
            payload = json.loads(item["payload_json"])
            _send_jarvis_notification(payload)
            with connect_db() as db:
                db.execute(
                    """
                    UPDATE notification_outbox
                       SET status='delivered', last_error=NULL, updated_at=?
                     WHERE event_id=? AND status='sending'
                    """,
                    (utc_now(), item["event_id"]),
                )
            delivered += 1
        except Exception as exc:
            attempts = int(item["attempts"])
            retry = attempts < JARVIS_NOTIFICATION_MAX_ATTEMPTS
            delay_seconds = min(900, 15 * (2 ** max(0, attempts - 1)))
            next_attempt = (
                datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
            ).isoformat()
            with connect_db() as db:
                db.execute(
                    """
                    UPDATE notification_outbox
                       SET status=?, next_attempt_at=?, last_error=?, updated_at=?
                     WHERE event_id=? AND status='sending'
                    """,
                    (
                        "retry" if retry else "failed",
                        next_attempt,
                        f"{type(exc).__name__}: {exc}"[:500],
                        utc_now(),
                        item["event_id"],
                    ),
                )
            LOG.warning(
                "Jarvis notification %s delivery attempt %s/%s failed (%s)",
                item["event_id"],
                attempts,
                JARVIS_NOTIFICATION_MAX_ATTEMPTS,
                type(exc).__name__,
            )
    return delivered


def _jarvis_notification_dispatch_loop() -> None:
    while not JARVIS_NOTIFICATION_DISPATCH_STOP.is_set():
        try:
            dispatch_jarvis_notifications_once()
        except Exception:
            LOG.exception("Jarvis notification dispatcher failed")
        JARVIS_NOTIFICATION_DISPATCH_STOP.wait(5)


@app.on_event("startup")
def on_startup() -> None:
    global JARVIS_NOTIFICATION_DISPATCH_THREAD
    initialize_database()
    cleanup_orphaned_source_preview_files()
    if JARVIS_NOTIFICATION_DISPATCH_THREAD is None or not JARVIS_NOTIFICATION_DISPATCH_THREAD.is_alive():
        JARVIS_NOTIFICATION_DISPATCH_STOP.clear()
        JARVIS_NOTIFICATION_DISPATCH_THREAD = threading.Thread(
            target=_jarvis_notification_dispatch_loop,
            name="playframe-jarvis-notifications",
            daemon=True,
        )
        JARVIS_NOTIFICATION_DISPATCH_THREAD.start()


@app.on_event("shutdown")
def on_shutdown() -> None:
    JARVIS_NOTIFICATION_DISPATCH_STOP.set()


def require_worker(authorization: str | None = Header(default=None)) -> None:
    if not WORKER_TOKEN:
        raise HTTPException(status_code=503, detail="Worker authentication is not configured")
    if authorization != f"Bearer {WORKER_TOKEN}":
        raise HTTPException(status_code=401, detail="Invalid worker credentials")


class WorkerHeartbeat(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    hostname: str = Field(min_length=1, max_length=255)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    scan_count: int = Field(default=0, ge=0)


class JobRegistration(BaseModel):
    source_path: str = Field(min_length=1, max_length=1024)
    size_bytes: int = Field(ge=0)
    modified_ns: int = Field(ge=0)
    game_profile: str = Field(default="auto", max_length=64)


class JobClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class WorkerDeletionClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class WorkerDeletionUpdate(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    error: str | None = Field(default=None, max_length=500)


class WorkerVisionRequest(BaseModel):
    job_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    worker_id: str = Field(min_length=1, max_length=128)
    operation: Literal["game_detection", "pov_batch"]
    prompt: str = Field(min_length=1, max_length=18000)
    images: list[str] = Field(min_length=1, max_length=16)


class JobProgressUpdate(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    status: Literal["staging", "staged", "analyzing", "analyzed", "failed"]
    progress: float = Field(ge=0, le=100)
    message: str = Field(min_length=1, max_length=500)
    staged_path: str | None = Field(default=None, max_length=1024)
    source_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    analysis_report: dict[str, Any] | None = None


class SettingsUpdate(BaseModel):
    stage3_vision_provider: Literal["local", "openrouter"] | None = None
    raw_folder: str | None = None
    output_folder: str | None = None
    default_game_profile: Literal["auto", "mlbb", "codm", "world_war_z", "left_4_dead_2", "generic"] | None = None
    target_duration: str | None = None
    render_quality: str | None = None
    max_parallel_jobs: int | None = Field(default=None, ge=1, le=1)
    output_profiles: list[str] | None = None
    production_mode: Literal["assisted", "autonomous"] | None = None
    music_enabled: bool | None = None
    music_library_folder: str | None = Field(default=None, max_length=1024)
    music_selection_count: int | None = Field(default=None, ge=1, le=3)
    youtube_auto_upload: bool | None = None
    youtube_privacy_status: Literal["private", "unlisted", "public"] | None = None


class CreativePlanApprovalRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reviewed_candidate_ids: list[str] = Field(default_factory=list, max_length=6)


class CreativePlanCaptionUpdate(BaseModel):
    candidate_id: str = Field(min_length=1, max_length=24)
    caption_overlay: str = Field(max_length=180)


class CreativePlanCaptionsUpdate(BaseModel):
    expected_plan_updated_at: str = Field(min_length=1, max_length=64)
    captions: list[CreativePlanCaptionUpdate] = Field(min_length=1, max_length=6)


class PreviewRequestPayload(BaseModel):
    candidate_id: str = Field(min_length=1, max_length=24)


class WorkerPreviewClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class WorkerPreviewFailureRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    error: str = Field(min_length=1, max_length=500)


class WorkerRenderClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class WorkerRenderProgressRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    progress: float = Field(ge=0, le=95)
    message: str = Field(min_length=1, max_length=500)


class WorkerRenderPreparedRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    manifest: dict[str, Any]


class WorkerRenderFinalizeRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class WorkerRenderFailureRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    error: str = Field(min_length=1, max_length=500)


class AutonomousAdvanceRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)



class PublishRequestPayload(BaseModel):
    platform: Literal["youtube_shorts"] = "youtube_shorts"


class WorkerPublishClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class WorkerPublishProgressRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    progress: float = Field(ge=0, le=99)
    message: str = Field(min_length=1, max_length=500)


class WorkerPublishSessionRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    session_url: str = Field(min_length=1, max_length=2048)


class WorkerPublishUploadedRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    video_id: str = Field(min_length=1, max_length=128)


class WorkerPublishStatusRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    processing_status: Literal["processing", "succeeded", "failed", "terminated"]
    privacy_status: str = Field(default="", max_length=32)
    message: str = Field(min_length=1, max_length=500)


class WorkerPublishFailureRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    error: str = Field(min_length=1, max_length=500)


class WorkerMusicTrack(BaseModel):
    track_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    relative_path: str = Field(min_length=1, max_length=1024)
    file_size: int = Field(ge=1)
    mtime_ns: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=160)
    artist: str = Field(default="Unknown artist", max_length=160)
    genre: str = Field(default="", max_length=80)
    mood: list[str] = Field(default_factory=list, max_length=8)
    bpm: float | None = Field(default=None, ge=30, le=300)
    rights_verified: bool = False
    license_name: str = Field(default="", max_length=160)
    rights_holder: str = Field(default="", max_length=160)
    license_url: str = Field(default="", max_length=500)
    attribution: str = Field(default="", max_length=500)
    allowed_platforms: list[str] = Field(default_factory=list, max_length=2)
    commercial_use: bool = False
    metadata_error: str | None = Field(default=None, max_length=240)
    preview_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    preview_error: str | None = Field(default=None, max_length=240)


class WorkerMusicCatalogUpdate(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    library_folder: str = Field(min_length=1, max_length=1024)
    tracks: list[WorkerMusicTrack] = Field(default_factory=list, max_length=500)


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


def safe_relative_path(raw_path: str) -> str:
    normalized = raw_path.replace("\\", "/")
    candidate = PurePosixPath(normalized)
    if (
        not candidate.parts
        or candidate.is_absolute()
        or candidate.parts[0].endswith(":")
        or any(part in ("", ".", "..") for part in candidate.parts)
    ):
        raise HTTPException(status_code=422, detail="source_path must be a safe path relative to the raw folder")
    return candidate.as_posix()


def export_directory_name(source_path: str, source_size: int, source_mtime_ns: int) -> str:
    """Return a safe, readable folder name stable across reprocessing of the same source."""
    source_name = PurePosixPath(str(source_path).replace("\\", "/")).stem
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", source_name).strip("._-")[:64]
    slug = slug or "gameplay"
    identity = f"{source_path}\\0{int(source_size)}\\0{int(source_mtime_ns)}"
    suffix = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{suffix}"


def serialize_render(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    raw_manifest = result.pop("output_manifest_json", None)
    if raw_manifest:
        try:
            result["output_manifest"] = json.loads(raw_manifest)
        except (TypeError, json.JSONDecodeError):
            result["output_manifest"] = None
    else:
        result["output_manifest"] = None
    result.pop("plan_json", None)
    return result


def serialize_job(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    raw_analysis = result.pop("analysis_json", None)
    raw_creative_plan = result.pop("creative_plan_json", None)
    if raw_analysis:
        try:
            result["analysis_report"] = json.loads(raw_analysis)
        except (TypeError, json.JSONDecodeError):
            result["analysis_report"] = None
    else:
        result["analysis_report"] = None
    if raw_creative_plan:
        try:
            result["creative_plan"] = json.loads(raw_creative_plan)
        except (TypeError, json.JSONDecodeError):
            result["creative_plan"] = None
    else:
        result["creative_plan"] = None
    raw_reviewed = result.pop("creative_plan_reviewed_json", None)
    if raw_reviewed:
        try:
            reviewed = json.loads(raw_reviewed)
            result["creative_plan_reviewed_candidate_ids"] = reviewed if isinstance(reviewed, list) else []
        except (TypeError, json.JSONDecodeError):
            result["creative_plan_reviewed_candidate_ids"] = []
    else:
        result["creative_plan_reviewed_candidate_ids"] = []
    raw_machine_decision = result.pop("creative_plan_machine_decision_json", None)
    if raw_machine_decision:
        try:
            result["creative_plan_machine_decision"] = json.loads(raw_machine_decision)
        except (TypeError, json.JSONDecodeError):
            result["creative_plan_machine_decision"] = None
    else:
        result["creative_plan_machine_decision"] = None
    return result


def claim_next_job(worker_id: str) -> dict[str, Any] | None:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    stale_before = (now_dt - timedelta(seconds=90)).isoformat()
    lease_expires = (now_dt + timedelta(seconds=JOB_LEASE_SECONDS)).isoformat()

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        worker = db.execute(
            "SELECT status, last_seen FROM workers WHERE id = ?", (worker_id,)
        ).fetchone()
        if not worker or worker["status"] != "online" or worker["last_seen"] < stale_before:
            raise HTTPException(status_code=409, detail="Worker must send a recent heartbeat before claiming jobs")

        # An interrupted staging copy is safe to redo from the immutable raw source.
        db.execute(
            """
            UPDATE jobs
               SET status='queued', progress=0,
                   message='Worker lease expired; returned to intake queue',
                   claimed_by=NULL, lease_expires_at=NULL,
                   staged_path=NULL, source_sha256=NULL, updated_at=?
             WHERE status='staging'
               AND lease_expires_at IS NOT NULL
               AND lease_expires_at <= ?
            """,
            (now, now),
        )

        # Analysis can resume only on the worker that owns the local SSD scratch copy.
        db.execute(
            """
            UPDATE jobs
               SET status='staged', progress=100,
                   message='Analysis lease expired; verified local staging retained for retry',
                   lease_expires_at=NULL, updated_at=?
             WHERE status='analyzing'
               AND claimed_by=?
               AND lease_expires_at IS NOT NULL
               AND lease_expires_at <= ?
            """,
            (now, worker_id, now),
        )

        row = db.execute(
            "SELECT id FROM jobs WHERE status='queued' ORDER BY created_at ASC, id ASC LIMIT 1"
        ).fetchone()
        if row is not None:
            db.execute(
                """
                UPDATE jobs
                   SET status='staging', progress=0,
                       message='Claimed; preparing local SSD staging',
                       claimed_by=?, lease_expires_at=?,
                       attempt_count=attempt_count+1, staged_path=NULL,
                       source_sha256=NULL, updated_at=?
                 WHERE id=? AND status='queued'
                """,
                (worker_id, lease_expires, now, row["id"]),
            )
            claimed = db.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
            return serialize_job(claimed)

        # The same worker resumes analysis because its staged media lives on its local SSD.
        staged = db.execute(
            """
            SELECT id FROM jobs
             WHERE status='staged' AND claimed_by=? AND staged_path IS NOT NULL
             ORDER BY updated_at ASC, id ASC LIMIT 1
            """,
            (worker_id,),
        ).fetchone()
        if staged is None:
            return None

        db.execute(
            """
            UPDATE jobs
               SET status='analyzing', progress=0,
                   message='Claimed; preparing local gameplay analysis',
                   lease_expires_at=?,
                   analysis_attempt_count=analysis_attempt_count+1,
                   updated_at=?
             WHERE id=? AND status='staged' AND claimed_by=?
            """,
            (lease_expires, now, staged["id"], worker_id),
        )
        claimed = db.execute("SELECT * FROM jobs WHERE id = ?", (staged["id"],)).fetchone()
        return serialize_job(claimed)


def claim_next_deletion(worker_id: str) -> dict[str, Any] | None:
    """Lease one explicitly requested job cleanup to its owning worker."""
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    stale_before = (now_dt - timedelta(seconds=90)).isoformat()
    lease_expires = (now_dt + timedelta(seconds=JOB_LEASE_SECONDS)).isoformat()

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        worker = db.execute(
            "SELECT status, last_seen FROM workers WHERE id=?", (worker_id,)
        ).fetchone()
        if not worker or worker["status"] != "online" or worker["last_seen"] < stale_before:
            raise HTTPException(status_code=409, detail="Worker must send a recent heartbeat before claiming deletions")

        row = db.execute(
            """
            SELECT * FROM job_deletion_requests
             WHERE status='queued'
                OR (status='claimed' AND lease_expires_at IS NOT NULL AND lease_expires_at<=?)
             ORDER BY created_at ASC, id ASC LIMIT 1
            """,
            (now,),
        ).fetchone()
        if row is None:
            return None

        changed = db.execute(
            """
            UPDATE job_deletion_requests
               SET status='claimed', claimed_by=?, lease_expires_at=?, error=NULL, updated_at=?
             WHERE id=? AND (
                   status='queued'
                   OR (status='claimed' AND lease_expires_at IS NOT NULL AND lease_expires_at<=?)
             )
            """,
            (worker_id, lease_expires, now, row["id"], now),
        )
        if changed.rowcount != 1:
            return None

        return {
            "id": row["id"],
            "job_id": row["job_id"],
            "source_path": row["source_path"],
            "source_size": row["source_size"],
            "source_mtime_ns": row["source_mtime_ns"],
            "preview_ids": json.loads(row["preview_ids_json"] or "[]"),
            "render_ids": json.loads(row["render_ids_json"] or "[]"),
        }


def update_job_progress(job_id: str, payload: JobProgressUpdate) -> dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    lease_expires = (now_dt + timedelta(seconds=JOB_LEASE_SECONDS)).isoformat()

    staged_path: str | None = None
    source_sha256: str | None = None
    analysis_json: str | None = None

    if payload.status == "staged":
        if payload.progress != 100 or not payload.staged_path or not payload.source_sha256:
            raise HTTPException(
                status_code=422,
                detail="Staged jobs require 100% progress, a relative staged path, and a SHA-256 checksum",
            )
        staged_path = safe_relative_path(payload.staged_path)
        if not staged_path.startswith(f"jobs/{job_id}/"):
            raise HTTPException(status_code=422, detail="staged_path must be inside this job's scratch directory")
        if not all(ch in "0123456789abcdef" for ch in payload.source_sha256.lower()):
            raise HTTPException(status_code=422, detail="source_sha256 must be a 64-character hexadecimal digest")
        source_sha256 = payload.source_sha256.lower()
    elif payload.status == "analyzed":
        if payload.progress != 100 or not payload.analysis_report:
            raise HTTPException(
                status_code=422,
                detail="Analyzed jobs require 100% progress and a structured analysis report",
            )
        if payload.analysis_report.get("schema_version") != 1:
            raise HTTPException(status_code=422, detail="Unsupported analysis report schema version")
        if not isinstance(payload.analysis_report.get("candidates"), list):
            raise HTTPException(status_code=422, detail="Analysis report candidates must be a list")
        analysis_json = json.dumps(payload.analysis_report, ensure_ascii=False, separators=(",", ":"))
        if len(analysis_json.encode("utf-8")) > 512 * 1024:
            raise HTTPException(status_code=413, detail="Analysis report exceeds the 512 KiB storage limit")
    elif payload.progress >= 100:
        raise HTTPException(status_code=422, detail="Only staged or analyzed jobs may report 100% progress")

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        expected_status = "analyzing" if payload.status in {"analyzing", "analyzed"} else "staging"
        if payload.status == "failed":
            expected_status = job["status"] if job and job["status"] in {"staging", "analyzing"} else ""
        if (
            not job
            or job["status"] != expected_status
            or job["claimed_by"] != payload.worker_id
            or not job["lease_expires_at"]
            or job["lease_expires_at"] <= now
        ):
            raise HTTPException(status_code=409, detail="Job is not actively leased to this worker")

        worker_update = db.execute(
            "UPDATE workers SET status='online', last_seen=? WHERE id=?",
            (now, payload.worker_id),
        )
        if worker_update.rowcount != 1:
            raise HTTPException(status_code=409, detail="Worker registration was not found")

        if payload.status == "staging":
            db.execute(
                """
                UPDATE jobs SET progress=?, message=?, lease_expires_at=?, updated_at=?
                 WHERE id=? AND claimed_by=? AND status='staging'
                """,
                (payload.progress, payload.message, lease_expires, now, job_id, payload.worker_id),
            )
        elif payload.status == "staged":
            db.execute(
                """
                UPDATE jobs
                   SET status='staged', progress=100, message=?,
                       staged_path=?, source_sha256=?, lease_expires_at=NULL, updated_at=?
                 WHERE id=? AND claimed_by=? AND status='staging'
                """,
                (payload.message, staged_path, source_sha256, now, job_id, payload.worker_id),
            )
        elif payload.status == "analyzing":
            db.execute(
                """
                UPDATE jobs SET progress=?, message=?, lease_expires_at=?, updated_at=?
                 WHERE id=? AND claimed_by=? AND status='analyzing'
                """,
                (payload.progress, payload.message, lease_expires, now, job_id, payload.worker_id),
            )
        elif payload.status == "analyzed":
            db.execute(
                """
                UPDATE jobs
                   SET status='analyzed', progress=100, message=?,
                       analysis_json=?, analysis_updated_at=?,
                       autonomous_status='pending', autonomous_error=NULL,
                       autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                       lease_expires_at=NULL, updated_at=?
                 WHERE id=? AND claimed_by=? AND status='analyzing'
                """,
                (payload.message, analysis_json, now, now, job_id, payload.worker_id),
            )
        else:
            db.execute(
                """
                UPDATE jobs
                   SET status='failed', progress=?, message=?,
                       lease_expires_at=NULL, updated_at=?
                 WHERE id=? AND claimed_by=? AND status=?
                """,
                (payload.progress, payload.message, now, job_id, payload.worker_id, expected_status),
            )

        updated = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return serialize_job(updated)


def music_track_eligible(track: WorkerMusicTrack) -> bool:
    valid_platforms = {"tiktok", "youtube_shorts"}
    return bool(
        track.rights_verified
        and track.license_name.strip()
        and track.rights_holder.strip()
        and track.attribution.strip()
        and track.commercial_use
        and track.allowed_platforms
        and set(track.allowed_platforms).issubset(valid_platforms)
    )


def serialize_music_track(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    metadata = json.loads(result.pop("metadata_json"))
    result.update(metadata)
    result["rights_verified"] = bool(result["rights_verified"])
    result["eligible"] = bool(result["eligible"])
    result["preview_ready"] = bool(result["preview_ready"])
    result["active"] = bool(result["active"])
    result["rights_status"] = "verified" if result["rights_verified"] else "unverified"
    result.pop("worker_id", None)
    result.pop("mtime_ns", None)
    result.pop("active", None)
    return result


def read_music_catalog(db: sqlite3.Connection) -> dict[str, Any]:
    rows = db.execute(
        "SELECT * FROM music_tracks WHERE active=1 ORDER BY relative_path COLLATE NOCASE"
    ).fetchall()
    tracks = [serialize_music_track(row) for row in rows]
    return {
        "tracks": tracks,
        "total": len(tracks),
        "eligible": sum(1 for track in tracks if track["eligible"]),
        "preview_ready": sum(1 for track in tracks if track["preview_ready"]),
    }


def _youtube_metadata(render_row: sqlite3.Row, job_row: sqlite3.Row) -> tuple[str, str]:
    try:
        stored_plan = json.loads(render_row["plan_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        stored_plan = {}
    plan = stored_plan.get("plan") if isinstance(stored_plan, dict) else {}
    if not isinstance(plan, dict):
        plan = {}
    source_name = PurePosixPath(str(job_row["source_path"]).replace("\\", "/")).stem
    title = re.sub(r"\s+", " ", str(plan.get("plan_title") or source_name or "Gameplay highlights")).strip()
    title = title[:100] or "Gameplay highlights"
    description_parts = []
    caption = str(plan.get("post_caption") or "").strip()
    if caption:
        description_parts.append(caption)
    description_parts.append("#Shorts")
    description = "\n\n".join(description_parts)[:5000]
    return title, description


def _queue_youtube_upload(
    db: sqlite3.Connection,
    render_row: sqlite3.Row,
    job_row: sqlite3.Row,
    manifest: dict[str, Any],
    *,
    now: str,
) -> dict[str, Any]:
    account = db.execute(
        "SELECT platform FROM platform_accounts WHERE platform='youtube_shorts'"
    ).fetchone()
    if not account:
        raise HTTPException(status_code=409, detail="Connect a YouTube channel before queuing an upload")
    if render_row["status"] != "completed" or not manifest:
        raise HTTPException(status_code=409, detail="Only a verified completed export can be uploaded")
    output_file = safe_relative_path(str(manifest.get("output_file") or ""))
    size_bytes = int(manifest.get("size_bytes") or 0)
    digest = str(manifest.get("sha256") or "").lower()
    if size_bytes <= 0 or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise HTTPException(status_code=409, detail="The verified export manifest is incomplete")
    title, description = _youtube_metadata(render_row, job_row)
    settings = read_settings(db)
    privacy = str(settings.get("youtube_privacy_status") or "private")
    if privacy not in {"private", "unlisted", "public"}:
        privacy = "private"
    existing = db.execute(
        "SELECT * FROM publish_requests WHERE render_id=? AND platform='youtube_shorts'",
        (render_row["id"],),
    ).fetchone()
    if existing:
        if existing["status"] in {"queued", "uploading", "processing", "completed"}:
            return dict(existing)
        next_status = "processing" if existing["provider_video_id"] else "queued"
        db.execute(
            """
            UPDATE publish_requests
               SET status=?, claimed_by=NULL, lease_expires_at=NULL,
                   attempt_count=attempt_count+1, progress=0,
                   message=?, error=NULL, updated_at=?, completed_at=NULL
             WHERE id=?
            """,
            (
                next_status,
                "Resuming YouTube processing check" if next_status == "processing" else "Retry queued for YouTube upload",
                now,
                existing["id"],
            ),
        )
        return dict(db.execute("SELECT * FROM publish_requests WHERE id=?", (existing["id"],)).fetchone())

    request_id = uuid.uuid4().hex
    db.execute(
        """
        INSERT INTO publish_requests(
            id, render_id, job_id, platform, status, attempt_count, progress,
            message, output_file, size_bytes, sha256, title, description,
            privacy_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'youtube_shorts', 'queued', 0, 0,
                  'Queued for YouTube Shorts upload', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            request_id, render_row["id"], job_row["id"], output_file,
            size_bytes, digest, title, description, privacy, now, now,
        ),
    )
    return dict(db.execute("SELECT * FROM publish_requests WHERE id=?", (request_id,)).fetchone())


def claim_next_youtube_publish(payload: WorkerPublishClaimRequest) -> dict[str, Any] | None:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    lease_expires = (now_dt + timedelta(minutes=20)).isoformat()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """
            UPDATE publish_requests
               SET status=CASE WHEN provider_video_id IS NULL THEN 'queued' ELSE 'processing' END,
                   claimed_by=NULL, lease_expires_at=NULL,
                   message='Worker lease expired; upload can resume safely', updated_at=?
             WHERE platform='youtube_shorts'
               AND status IN ('uploading','processing')
               AND lease_expires_at IS NOT NULL AND lease_expires_at<=?
            """,
            (now, now),
        )
        worker = db.execute(
            "SELECT status, last_seen FROM workers WHERE id=?",
            (payload.worker_id,),
        ).fetchone()
        stale_before = (now_dt - timedelta(seconds=90)).isoformat()
        if not worker or worker["status"] != "online" or worker["last_seen"] < stale_before:
            raise HTTPException(status_code=409, detail="Worker must send a recent heartbeat before claiming publishing jobs")
        account = db.execute(
            "SELECT refresh_token_encrypted FROM platform_accounts WHERE platform='youtube_shorts'"
        ).fetchone()
        if not account:
            return None
        row = db.execute(
            """
            SELECT * FROM publish_requests
             WHERE platform='youtube_shorts'
               AND status IN ('queued','processing')
               AND (claimed_by IS NULL OR lease_expires_at IS NULL OR lease_expires_at<=?)
             ORDER BY CASE status WHEN 'queued' THEN 0 ELSE 1 END, created_at ASC
             LIMIT 1
            """,
            (now,),
        ).fetchone()
        if not row:
            return None
        next_status = "uploading" if not row["provider_video_id"] else "processing"
        claim_result = db.execute(
            """
            UPDATE publish_requests
               SET status=?, claimed_by=?, lease_expires_at=?,
                   attempt_count=attempt_count+?, updated_at=?
             WHERE id=? AND (claimed_by IS NULL OR lease_expires_at IS NULL OR lease_expires_at<=?)
            """,
            (next_status, payload.worker_id, lease_expires,
             1 if next_status == "uploading" else 0, now, row["id"], now),
        )
        if claim_result.rowcount != 1:
            return None
        claimed = db.execute(
            "SELECT * FROM publish_requests WHERE id=? AND claimed_by=?",
            (row["id"], payload.worker_id),
        ).fetchone()
    try:
        refresh_token = decrypt_secret(account["refresh_token_encrypted"])
        token_response = refresh_google_access_token(
            refresh_token=refresh_token,
            client_id=os.getenv("PLAYFRAME_YOUTUBE_CLIENT_ID", "").strip(),
            client_secret=os.getenv("PLAYFRAME_YOUTUBE_CLIENT_SECRET", "").strip(),
        )
        access_token = str(token_response.get("access_token") or "")
        if not access_token:
            raise PublishingProviderError("Google did not return a refreshed access token")
        session_url = (
            decrypt_secret(claimed["upload_session_encrypted"])
            if claimed["upload_session_encrypted"] else None
        )
    except (PublishingConfigurationError, PublishingProviderError, ValueError) as exc:
        with connect_db() as db:
            db.execute(
                """
                UPDATE publish_requests SET status='failed', error=?,
                    message='YouTube authentication failed; reconnect the channel',
                    claimed_by=NULL, lease_expires_at=NULL, updated_at=?
                 WHERE id=? AND claimed_by=?
                """,
                (str(exc)[:500], utc_now(), claimed["id"], payload.worker_id),
            )
        LOG.warning("Could not authorize YouTube publish request %s: %s", claimed["id"], exc)
        return None
    return {
        "id": claimed["id"],
        "mode": "poll" if claimed["provider_video_id"] else "upload",
        "output_file": claimed["output_file"],
        "size_bytes": claimed["size_bytes"],
        "sha256": claimed["sha256"],
        "title": claimed["title"],
        "description": claimed["description"],
        "privacy_status": claimed["privacy_status"],
        "upload_session_url": session_url,
        "video_id": claimed["provider_video_id"],
        "access_token": access_token,
    }


def update_youtube_publish_progress(
    publish_id: str, payload: WorkerPublishProgressRequest
) -> dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    lease_expires = (now_dt + timedelta(minutes=20)).isoformat()
    with connect_db() as db:
        result = db.execute(
            """
            UPDATE publish_requests
               SET progress=?, message=?, lease_expires_at=?, updated_at=?
             WHERE id=? AND platform='youtube_shorts' AND status='uploading'
               AND claimed_by=? AND lease_expires_at>?
            """,
            (payload.progress, payload.message[:500], lease_expires, now,
             publish_id, payload.worker_id, now),
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail="YouTube upload lease is no longer valid")
        return {"id": publish_id, "status": "uploading", "progress": payload.progress}


def save_youtube_upload_session(
    publish_id: str, payload: WorkerPublishSessionRequest
) -> dict[str, Any]:
    if not payload.session_url.startswith("https://www.googleapis.com/upload/youtube/"):
        raise HTTPException(status_code=422, detail="YouTube upload session URL is not trusted")
    encrypted = encrypt_secret(payload.session_url)
    now = utc_now()
    with connect_db() as db:
        result = db.execute(
            """
            UPDATE publish_requests SET upload_session_encrypted=?, updated_at=?
             WHERE id=? AND platform='youtube_shorts' AND status='uploading'
               AND claimed_by=? AND lease_expires_at>?
            """,
            (encrypted, now, publish_id, payload.worker_id, now),
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail="YouTube upload is no longer leased to this worker")
    return {"id": publish_id, "session_saved": True}


def mark_youtube_uploaded(
    publish_id: str, payload: WorkerPublishUploadedRequest
) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        row = db.execute(
            """
            SELECT * FROM publish_requests
             WHERE id=? AND platform='youtube_shorts' AND status='uploading'
               AND claimed_by=? AND lease_expires_at>?
            """,
            (publish_id, payload.worker_id, now),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="YouTube upload is no longer leased to this worker")
        provider_url = "https://www.youtube.com/watch?v=" + payload.video_id
        db.execute(
            """
            UPDATE publish_requests
               SET status='processing', progress=99, message='Uploaded to YouTube; waiting for video processing',
                   provider_video_id=?, provider_url=?, provider_processing_status='processing',
                   upload_session_encrypted=NULL, claimed_by=NULL, lease_expires_at=NULL,
                   updated_at=?
             WHERE id=? AND claimed_by=?
            """,
            (payload.video_id, provider_url, now, publish_id, payload.worker_id),
        )
    return {"id": publish_id, "status": "processing", "video_url": provider_url}


def update_youtube_processing_status(
    publish_id: str, payload: WorkerPublishStatusRequest
) -> dict[str, Any]:
    now = utc_now()
    if payload.processing_status == "succeeded":
        status = "completed"
        message = "YouTube finished processing the Short"
        error = None
        completed_at = now
        progress = 100
    elif payload.processing_status in {"failed", "terminated"}:
        status = "failed"
        message = "YouTube could not process this video"
        error = payload.message[:500]
        completed_at = None
        progress = 99
    else:
        status = "processing"
        message = payload.message[:500]
        error = None
        completed_at = None
        progress = 99
    with connect_db() as db:
        result = db.execute(
            """
            UPDATE publish_requests
               SET status=?, progress=?, message=?, error=?,
                   provider_processing_status=?, lease_expires_at=NULL,
                   claimed_by=NULL, completed_at=?, updated_at=?
             WHERE id=? AND platform='youtube_shorts' AND status='processing'
               AND claimed_by=? AND lease_expires_at>?
            """,
            (status, progress, message, error, payload.processing_status,
             completed_at, now, publish_id, payload.worker_id, now),
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail="YouTube processing check lease is no longer valid")
    return {"id": publish_id, "status": status, "message": message}


def fail_youtube_publish(
    publish_id: str, payload: WorkerPublishFailureRequest
) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        result = db.execute(
            """
            UPDATE publish_requests
               SET status='failed', error=?, message='YouTube upload failed',
                   lease_expires_at=NULL, claimed_by=NULL, updated_at=?
             WHERE id=? AND platform='youtube_shorts'
               AND status IN ('uploading','processing') AND claimed_by=?
               AND lease_expires_at>?
            """,
            (payload.error[:500], now, publish_id, payload.worker_id, now),
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail="YouTube publish request is no longer leased to this worker")
    return {"id": publish_id, "status": "failed"}


def read_settings(db: sqlite3.Connection) -> dict[str, Any]:
    rows = db.execute("SELECT key, value_json FROM settings").fetchall()
    result = {row["key"]: json.loads(row["value_json"]) for row in rows}
    result["openrouter_configured"] = bool(os.getenv("OPENROUTER_API_KEY"))
    result["openrouter_model"] = OPENROUTER_MODEL
    result["openrouter_vision_model"] = OPENROUTER_VISION_MODEL
    result["openrouter_vision_configured"] = bool(os.getenv("OPENROUTER_API_KEY"))
    result["jarvis_webhook_configured"] = jarvis_webhook_configured()
    result["rendering_enabled"] = RENDERING_ENABLED
    account = db.execute(
        "SELECT account_label, connected_at FROM platform_accounts WHERE platform='youtube_shorts'"
    ).fetchone()
    result["youtube_connected"] = account is not None
    result["youtube_account_label"] = account["account_label"] if account else ""
    result["youtube_oauth_configured"] = youtube_oauth_configured()
    result["publishing_encryption_configured"] = publishing_encryption_configured()
    return result


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if not auth_gate.enabled or auth_gate.is_valid_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return RedirectResponse("/", status_code=303)
    response = HTMLResponse((APP_ROOT / "login.html").read_text(encoding="utf-8"))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    if auth_gate.enabled and not auth_gate.is_valid_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return RedirectResponse("/login", status_code=303)
    response = HTMLResponse((APP_ROOT / "dashboard.html").read_text(encoding="utf-8"))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request):
    if not auth_gate.enabled:
        raise HTTPException(status_code=409, detail="Dashboard password authentication is not configured.")

    client_key = get_client_key(request)
    retry_after = auth_gate.login_retry_after(client_key)
    if retry_after:
        return JSONResponse(
            {"detail": "Too many failed attempts. Try again later."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    if not auth_gate.verify_password(payload.password):
        auth_gate.record_failed_login(client_key)
        return JSONResponse({"detail": "Incorrect password."}, status_code=401)

    auth_gate.clear_login_attempts(client_key)
    cookie_value = auth_gate.create_session()
    response = JSONResponse({"status": "authenticated"})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_value,
        max_age=12 * 60 * 60,
        path="/",
        secure=auth_gate.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/auth/logout")
def logout(request: Request):
    auth_gate.revoke_session(request.cookies.get(SESSION_COOKIE_NAME))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=auth_gate.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "playframe"}


@app.get("/api/dashboard")
def dashboard_data() -> dict[str, Any]:
    with connect_db() as db:
        stale_before = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        db.execute("UPDATE workers SET status = 'offline' WHERE last_seen < ?", (stale_before,))
        job_counts = {
            row["status"]: row["count"]
            for row in db.execute(
                """
                SELECT j.status, COUNT(*) AS count
                  FROM jobs j
                 WHERE COALESCE((
                       SELECT CASE
                              WHEN r.status='completed' AND r.output_manifest_json IS NOT NULL
                              THEN 'completed' ELSE '' END
                         FROM render_requests r
                        WHERE r.job_id=j.id
                          AND r.plan_updated_at=j.creative_plan_updated_at
                        ORDER BY r.created_at DESC, r.id DESC LIMIT 1
                 ), '') != 'completed'
                 GROUP BY j.status
                """
            )
        }
        render_counts = {
            row["status"]: row["count"]
            for row in db.execute("SELECT status, COUNT(*) AS count FROM render_requests GROUP BY status")
        }
        # Source jobs finish at "analyzed"; final video exports have their own lifecycle.
        counts = {
            key: value for key, value in job_counts.items() if key != "completed"
        }
        counts["render_queued"] = render_counts.get("queued", 0)
        counts["rendering"] = render_counts.get("rendering", 0)
        counts["publishing"] = render_counts.get("publishing", 0)
        counts["render_queue"] = (
            counts["render_queued"] + counts["rendering"] + counts["publishing"]
        )
        counts["rendered"] = render_counts.get("completed", 0)
        autonomous_failed_jobs = db.execute(
            """
            SELECT COUNT(*) AS count
              FROM jobs
             WHERE autonomous_status='failed'
               AND status!='failed'
               AND NOT EXISTS (
                   SELECT 1 FROM render_requests
                    WHERE render_requests.job_id=jobs.id
                      AND render_requests.status='failed'
               )
            """
        ).fetchone()["count"]
        counts["autonomous_failed"] = int(autonomous_failed_jobs)
        counts["failed"] = (
            job_counts.get("failed", 0)
            + render_counts.get("failed", 0)
            + counts["autonomous_failed"]
        )
        workers = [
            dict(row)
            for row in db.execute(
                "SELECT id, name, hostname, status, capabilities_json, scan_count, last_seen "
                "FROM workers ORDER BY last_seen DESC"
            )
        ]
        for worker in workers:
            worker["capabilities"] = json.loads(worker.pop("capabilities_json"))
        recent_jobs = [
            serialize_job(row)
            for row in db.execute(
                """
                SELECT j.*
                  FROM jobs j
                 WHERE COALESCE((
                       SELECT CASE
                              WHEN r.status='completed' AND r.output_manifest_json IS NOT NULL
                              THEN 'completed' ELSE '' END
                         FROM render_requests r
                        WHERE r.job_id=j.id
                          AND r.plan_updated_at=j.creative_plan_updated_at
                        ORDER BY r.created_at DESC, r.id DESC LIMIT 1
                 ), '') != 'completed'
                 ORDER BY j.created_at DESC
                 LIMIT 12
                """
            )
        ]
        for job in recent_jobs:
            plan_updated_at = job.get("creative_plan_updated_at")
            job["previews"] = [
                dict(row)
                for row in db.execute(
                    "SELECT id, candidate_id, source_start_seconds, source_end_seconds, status, error, created_at "
                    "FROM preview_requests WHERE job_id=? AND plan_updated_at=? ORDER BY created_at",
                    (job["id"], plan_updated_at or ""),
                )
            ] if plan_updated_at else []
            job["renders"] = [
                serialize_render(row)
                for row in db.execute(
                    "SELECT * FROM render_requests WHERE job_id=? AND plan_updated_at=? ORDER BY created_at DESC",
                    (job["id"], plan_updated_at or ""),
                )
            ]
        return {
            "counts": counts,
            "workers": workers,
            "recent_jobs": recent_jobs,
            "settings": read_settings(db),
            "music_library": read_music_catalog(db),
        }


@app.get("/api/jobs")
def list_jobs(limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(limit, 200))
    with connect_db() as db:
        rows = db.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return {"jobs": [serialize_job(row) for row in rows]}


@app.delete("/api/jobs/{job_id}")
def delete_failed_job(job_id: str) -> dict[str, Any]:
    """Queue complete cleanup of one failed job, including its original raw file.

    The worker validates the raw file identity before unlinking it. Database
    records are removed only after raw, scratch, preview and failed-render
    staging cleanup has completed successfully.
    """
    if not re.fullmatch(r"[0-9a-f]{24}", job_id):
        raise HTTPException(status_code=404, detail="Job not found")

    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        failed_render = db.execute(
            "SELECT id FROM render_requests WHERE job_id=? AND status='failed' LIMIT 1",
            (job_id,),
        ).fetchone()
        if job["status"] != "deleting" and not (
            job["status"] == "failed"
            or job["autonomous_status"] == "failed"
            or failed_render
        ):
            raise HTTPException(
                status_code=409,
                detail="Only jobs with failed processing, autonomous planning, or rendering can be deleted",
            )

        active_statuses = ("queued", "staging", "staged", "analyzing", "deleting")
        placeholders = ",".join("?" for _ in active_statuses)
        active_attempt = db.execute(
            f"""
            SELECT id FROM jobs
             WHERE id!=? AND source_path=? AND source_size=? AND source_mtime_ns=?
               AND status IN ({placeholders})
             LIMIT 1
            """,
            (job_id, job["source_path"], job["source_size"], job["source_mtime_ns"], *active_statuses),
        ).fetchone()
        if active_attempt:
            raise HTTPException(
                status_code=409,
                detail="Another processing attempt for this recording is active; delete is blocked to protect its source.",
            )

        active_render = db.execute(
            "SELECT id FROM render_requests WHERE job_id=? AND status IN ('queued','rendering','publishing') LIMIT 1",
            (job_id,),
        ).fetchone()
        if active_render:
            raise HTTPException(status_code=409, detail="Wait for the active render to finish before deleting this recording")

        active_publish = db.execute(
            "SELECT id FROM publish_requests WHERE job_id=? AND status IN ('queued','uploading','processing') LIMIT 1",
            (job_id,),
        ).fetchone()
        if active_publish:
            raise HTTPException(status_code=409, detail="Wait for the active publishing task to finish before deleting this recording")

        completed_render = db.execute(
            "SELECT id FROM render_requests WHERE job_id=? AND status='completed' LIMIT 1",
            (job_id,),
        ).fetchone()
        published_video = db.execute(
            "SELECT id FROM publish_requests WHERE job_id=? AND provider_video_id IS NOT NULL LIMIT 1",
            (job_id,),
        ).fetchone()
        if completed_render or published_video:
            raise HTTPException(
                status_code=409,
                detail="This recording has a verified export or a published video. Delete is blocked to protect completed deliverables.",
            )

        preview_ids = [
            row["id"] for row in db.execute(
                "SELECT id FROM preview_requests WHERE job_id=?", (job_id,)
            ).fetchall()
        ]
        render_ids = [
            row["id"] for row in db.execute(
                "SELECT id FROM render_requests WHERE job_id=?", (job_id,)
            ).fetchall()
        ]

        existing = db.execute(
            "SELECT * FROM job_deletion_requests WHERE job_id=?", (job_id,)
        ).fetchone()
        if existing and existing["status"] == "claimed" and existing["lease_expires_at"] and existing["lease_expires_at"] > now:
            raise HTTPException(status_code=409, detail="Cleanup is already running for this recording")

        deletion_id = existing["id"] if existing else uuid.uuid4().hex
        if existing:
            db.execute(
                """
                UPDATE job_deletion_requests
                   SET status='queued', claimed_by=NULL, lease_expires_at=NULL,
                       error=NULL, preview_ids_json=?, render_ids_json=?, updated_at=?
                 WHERE id=?
                """,
                (json.dumps(preview_ids), json.dumps(render_ids), now, deletion_id),
            )
        else:
            db.execute(
                """
                INSERT INTO job_deletion_requests(
                    id, job_id, source_path, source_size, source_mtime_ns,
                    preview_ids_json, render_ids_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    deletion_id, job_id, job["source_path"], job["source_size"],
                    job["source_mtime_ns"], json.dumps(preview_ids),
                    json.dumps(render_ids), now, now,
                ),
            )

        db.execute(
            """
            UPDATE jobs
               SET status='deleting', progress=0,
                   message='Cleanup queued; waiting for the worker to remove the raw source and temporary files',
                   claimed_by=NULL, lease_expires_at=NULL,
                   autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                   updated_at=?
             WHERE id=?
            """,
            (now, job_id),
        )
        return {"deletion": {"id": deletion_id, "status": "queued"}, "job_id": job_id}


@app.post("/api/jobs/{job_id}/reprocess")
def reprocess_job(job_id: str) -> dict[str, Any]:
    """Create a fresh processing run while retaining the original job and its exports.

    The laptop worker verifies that the original raw file still exists and still
    matches the recorded size/mtime before it stages any bytes.
    """
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        source = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not source:
            raise HTTPException(status_code=404, detail="Source recording not found")
        active_attempt = db.execute(
            """
            SELECT id FROM jobs
             WHERE source_path=? AND source_size=? AND source_mtime_ns=?
               AND status IN ('queued','staging','staged','analyzing','deleting')
             LIMIT 1
            """,
            (source["source_path"], source["source_size"], source["source_mtime_ns"]),
        ).fetchone()
        if active_attempt:
            raise HTTPException(
                status_code=409,
                detail="This recording already has an active processing attempt",
            )
        new_job_id = uuid.uuid4().hex[:24]
        run_nonce = uuid.uuid4().hex
        fingerprint = hashlib.sha256(
            f"{source['source_fingerprint']}\\0reprocess\\0{run_nonce}".encode("utf-8")
        ).hexdigest()
        db.execute(
            """
            INSERT INTO jobs(
                id, source_path, source_size, source_mtime_ns, source_fingerprint,
                game_profile, status, progress, message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'queued', 0,
                      'Reprocessing requested; waiting for worker verification', ?, ?)
            """,
            (
                new_job_id, source["source_path"], source["source_size"],
                source["source_mtime_ns"], fingerprint, source["game_profile"], now, now,
            ),
        )
        row = db.execute("SELECT * FROM jobs WHERE id=?", (new_job_id,)).fetchone()
        return {"created": True, "job": serialize_job(row)}


@app.get("/api/archive")
def list_archive(limit: int = 50, offset: int = 0, q: str = "") -> dict[str, Any]:
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    query = str(q or "").strip()[:200]
    where = "r.status='completed' AND r.output_manifest_json IS NOT NULL"
    params: list[Any] = []
    if query:
        where += " AND instr(lower(j.source_path), lower(?)) > 0"
        params.append(query)
    with connect_db() as db:
        total = int(db.execute(
            f"SELECT COUNT(*) FROM render_requests r JOIN jobs j ON j.id=r.job_id WHERE {where}",
            params,
        ).fetchone()[0])
        rows = db.execute(
            f"""
            SELECT r.*, j.source_path, j.source_size, j.source_mtime_ns,
                   j.game_profile, j.id AS source_job_id
              FROM render_requests r
              JOIN jobs j ON j.id=r.job_id
             WHERE {where}
             ORDER BY COALESCE(r.completed_at, r.updated_at) DESC, r.id DESC
             LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()
        items = []
        for row in rows:
            item = serialize_render(row)
            item["source_name"] = PurePosixPath(str(row["source_path"]).replace("\\", "/")).name
            item["output_file"] = (item.get("output_manifest") or {}).get("output_file")
            item["publishing"] = [
                dict(publish)
                for publish in db.execute(
                    "SELECT id, platform, status, progress, message, provider_url, error, created_at, updated_at, completed_at "
                    "FROM publish_requests WHERE render_id=? ORDER BY created_at DESC",
                    (row["id"],),
                ).fetchall()
            ]
            items.append(item)
        return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.post("/api/archive/{render_id}/publish")
def queue_archive_publish(render_id: str, payload: PublishRequestPayload) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        render_row = db.execute(
            "SELECT * FROM render_requests WHERE id=?",
            (render_id,),
        ).fetchone()
        if not render_row:
            raise HTTPException(status_code=404, detail="Export not found")
        job_row = db.execute(
            "SELECT * FROM jobs WHERE id=?",
            (render_row["job_id"],),
        ).fetchone()
        if not job_row:
            raise HTTPException(status_code=404, detail="Source recording not found")
        manifest = json.loads(render_row["output_manifest_json"] or "{}")
        queued = _queue_youtube_upload(db, render_row, job_row, manifest, now=now)
        return {
            "publish": {
                "id": queued["id"],
                "platform": queued["platform"],
                "status": queued["status"],
                "message": queued["message"],
            }
        }


@app.get("/api/music")
def get_music_catalog() -> dict[str, Any]:
    with connect_db() as db:
        return read_music_catalog(db)


@app.get("/api/music/{track_id}/preview")
def get_music_preview(track_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", track_id):
        raise HTTPException(status_code=404, detail="Music preview not found")
    with connect_db() as db:
        row = db.execute(
            "SELECT preview_ready FROM music_tracks WHERE track_id=? AND active=1",
            (track_id,),
        ).fetchone()
    preview_path = PREVIEW_ROOT / "music" / f"{track_id}.mp3"
    if not row or not row["preview_ready"] or not preview_path.is_file():
        raise HTTPException(status_code=404, detail="Music preview is not available")
    return FileResponse(preview_path, media_type="audio/mpeg", headers={"Content-Disposition": "inline"})


@app.get("/api/integrations/youtube/connect")
def start_youtube_oauth() -> RedirectResponse:
    if not youtube_oauth_configured():
        raise HTTPException(
            status_code=503,
            detail="Configure PLAYFRAME_YOUTUBE_CLIENT_ID, PLAYFRAME_YOUTUBE_CLIENT_SECRET, and PLAYFRAME_YOUTUBE_REDIRECT_URI first.",
        )
    if not publishing_encryption_configured():
        raise HTTPException(
            status_code=503,
            detail="Configure PLAYFRAME_OAUTH_ENCRYPTION_KEY before connecting YouTube.",
        )
    state = secrets.token_urlsafe(40)
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    expires = (now_dt + timedelta(minutes=10)).isoformat()
    with connect_db() as db:
        db.execute("DELETE FROM publishing_oauth_states WHERE expires_at<=?", (now,))
        db.execute(
            """
            INSERT INTO publishing_oauth_states(state_hash, platform, code_verifier, created_at, expires_at)
            VALUES (?, 'youtube_shorts', ?, ?, ?)
            """,
            (hashlib.sha256(state.encode("utf-8")).hexdigest(), verifier, now, expires),
        )
    params = {
        "client_id": os.getenv("PLAYFRAME_YOUTUBE_CLIENT_ID", "").strip(),
        "redirect_uri": os.getenv("PLAYFRAME_YOUTUBE_REDIRECT_URI", "").strip(),
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params),
        status_code=302,
    )


@app.get("/api/integrations/youtube/callback")
def finish_youtube_oauth(request: Request) -> RedirectResponse:
    state = request.query_params.get("state", "")
    code = request.query_params.get("code", "")
    if not state or not code:
        return RedirectResponse("/?youtube_error=authorization_cancelled", status_code=303)
    now = utc_now()
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    with connect_db() as db:
        saved = db.execute(
            """
            SELECT * FROM publishing_oauth_states
             WHERE state_hash=? AND platform='youtube_shorts' AND expires_at>?
            """,
            (state_hash, now),
        ).fetchone()
        if not saved:
            return RedirectResponse("/?youtube_error=invalid_or_expired_state", status_code=303)
        db.execute("DELETE FROM publishing_oauth_states WHERE state_hash=?", (state_hash,))
        existing = db.execute(
            "SELECT refresh_token_encrypted FROM platform_accounts WHERE platform='youtube_shorts'"
        ).fetchone()
    try:
        tokens = exchange_google_code(
            code=code,
            code_verifier=saved["code_verifier"],
            client_id=os.getenv("PLAYFRAME_YOUTUBE_CLIENT_ID", "").strip(),
            client_secret=os.getenv("PLAYFRAME_YOUTUBE_CLIENT_SECRET", "").strip(),
            redirect_uri=os.getenv("PLAYFRAME_YOUTUBE_REDIRECT_URI", "").strip(),
        )
        refresh_token = str(tokens.get("refresh_token") or "")
        if not refresh_token and existing:
            refresh_token = decrypt_secret(existing["refresh_token_encrypted"])
        if not refresh_token:
            raise PublishingProviderError(
                "Google did not return a refresh token. Reconnect and approve offline access."
            )
        access_token = str(tokens.get("access_token") or "")
        if not access_token:
            raise PublishingProviderError("Google did not return an access token")
        account_label = get_google_channel_title(access_token)
        encrypted_refresh = encrypt_secret(refresh_token)
        scopes = str(tokens.get("scope") or "")
        with connect_db() as db:
            db.execute(
                """
                INSERT INTO platform_accounts(
                    platform, account_label, refresh_token_encrypted, scopes, connected_at, updated_at
                ) VALUES ('youtube_shorts', ?, ?, ?, ?, ?)
                ON CONFLICT(platform) DO UPDATE SET
                    account_label=excluded.account_label,
                    refresh_token_encrypted=excluded.refresh_token_encrypted,
                    scopes=excluded.scopes,
                    updated_at=excluded.updated_at
                """,
                (account_label, encrypted_refresh, scopes, now, now),
            )
        return RedirectResponse("/?youtube_connected=1", status_code=303)
    except (PublishingConfigurationError, PublishingProviderError, ValueError) as exc:
        LOG.warning("YouTube account connection failed: %s", exc)
        return RedirectResponse("/?youtube_error=connection_failed", status_code=303)


@app.post("/api/integrations/youtube/disconnect")
def disconnect_youtube() -> dict[str, str]:
    with connect_db() as db:
        db.execute("DELETE FROM platform_accounts WHERE platform='youtube_shorts'")
        db.execute(
            "UPDATE settings SET value_json='false' WHERE key='youtube_auto_upload'"
        )
        db.execute(
            """
            UPDATE publish_requests
               SET status='failed', error='YouTube account was disconnected',
                   message='Reconnect YouTube before retrying this upload',
                   upload_session_encrypted=NULL,
                   claimed_by=NULL, lease_expires_at=NULL, updated_at=?
             WHERE platform='youtube_shorts' AND status IN ('queued','uploading','processing')
            """,
            (utc_now(),),
        )
    return {"status": "disconnected"}


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    with connect_db() as db:
        return read_settings(db)



@app.post("/api/jobs/{job_id}/analysis/regenerate")
def regenerate_job_highlights(job_id: str) -> dict[str, Any]:
    """Queue a fresh local analysis using the same worker-owned verified SSD copy."""
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] != "analyzed":
            raise HTTPException(status_code=409, detail="Highlights can only be regenerated for an analyzed recording")
        if not job["claimed_by"] or not job["staged_path"] or not job["source_sha256"]:
            raise HTTPException(status_code=409, detail="The worker-owned verified local source copy is unavailable")

        active_render = db.execute(
            "SELECT id FROM render_requests WHERE job_id=? AND status IN ('queued','rendering','publishing') LIMIT 1",
            (job_id,),
        ).fetchone()
        if active_render:
            raise HTTPException(status_code=409, detail="Wait for the active render to finish before regenerating highlights")

        old_previews = db.execute(
            "SELECT id FROM preview_requests WHERE job_id=?",
            (job_id,),
        ).fetchall()
        db.execute(
            """
            UPDATE preview_requests
               SET status='stale', claimed_by=NULL, lease_expires_at=NULL,
                   error='Highlight analysis was regenerated', updated_at=?
             WHERE job_id=? AND status!='stale'
            """,
            (now, job_id),
        )
        db.execute(
            """
            UPDATE render_requests
               SET status='stale', lease_expires_at=NULL,
                   message='Highlight analysis was regenerated', updated_at=?
             WHERE job_id=? AND status IN ('failed','queued')
            """,
            (now, job_id),
        )
        db.execute(
            """
            UPDATE jobs
               SET status='staged', progress=100,
                   message='Highlight regeneration queued; reusing the verified local source copy',
                   analysis_json=NULL, analysis_updated_at=NULL,
                   creative_plan_json=NULL, creative_plan_updated_at=NULL,
                   creative_plan_approval='pending', creative_plan_reviewed_json='[]',
                   creative_plan_approved_at=NULL, creative_plan_machine_approved_at=NULL,
                   creative_plan_machine_decision_json=NULL,
                   autonomous_status='idle', autonomous_error=NULL,
                   autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                   lease_expires_at=NULL, updated_at=?
             WHERE id=? AND status='analyzed'
            """,
            (now, job_id),
        )
        for preview in old_previews:
            (PREVIEW_ROOT / f"{preview['id']}.mp4").unlink(missing_ok=True)
        updated = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return {"job": serialize_job(updated), "analysis_queued": True}


@app.post("/api/jobs/{job_id}/creative-plan")
def create_job_creative_plan(job_id: str) -> dict[str, Any]:
    api_key = os.getenv("OPENROUTER_API_KEY", "")
    if not api_key:
        raise HTTPException(status_code=503, detail="OpenRouter creative director is not configured")

    with connect_db() as db:
        job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] != "analyzed" or not job["analysis_json"]:
            raise HTTPException(status_code=409, detail="Only analyzed jobs can receive a creative plan")
        try:
            analysis_report = json.loads(job["analysis_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=409, detail="The stored analysis report is unreadable") from exc
        original_analysis_json = job["analysis_json"]
        settings = read_settings(db)

    try:
        creative_plan = generate_edit_plan(
            api_key=api_key,
            model=os.getenv("OPENROUTER_MODEL", "openrouter/auto"),
            analysis_report=analysis_report,
            settings=settings,
        )
    except CreativeDirectorError as exc:
        raise HTTPException(status_code=502, detail=f"Creative Director failed: {exc}") from exc

    now = utc_now()
    with connect_db() as db:
        current = db.execute(
            "SELECT status, analysis_json FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if (
            not current
            or current["status"] != "analyzed"
            or current["analysis_json"] != original_analysis_json
        ):
            raise HTTPException(
                status_code=409,
                detail="The analysis changed while the creative plan was being generated; refresh and retry",
            )
        stale_previews = db.execute(
            "SELECT id FROM preview_requests WHERE job_id=?",
            (job_id,),
        ).fetchall()
        db.execute(
            "UPDATE preview_requests SET status='stale', lease_expires_at=NULL, updated_at=? WHERE job_id=?",
            (now, job_id),
        )
        db.execute(
            """
            UPDATE render_requests
               SET status='stale', lease_expires_at=NULL, message='Creative plan was regenerated', updated_at=?
             WHERE job_id=? AND status IN ('queued', 'rendering', 'publishing')
            """,
            (now, job_id),
        )
        db.execute(
            """
            UPDATE jobs
               SET creative_plan_json=?, creative_plan_updated_at=?,
                   creative_plan_approval='pending', creative_plan_reviewed_json='[]',
                   creative_plan_approved_at=NULL, creative_plan_machine_approved_at=NULL,
                   creative_plan_machine_decision_json=NULL,
                   autonomous_status='idle', autonomous_error=NULL,
                   autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                   updated_at=?
             WHERE id=? AND status='analyzed'
            """,
            (
                json.dumps(creative_plan, ensure_ascii=False, separators=(",", ":")),
                now,
                now,
                job_id,
            ),
        )
        for preview in stale_previews:
            (PREVIEW_ROOT / f"{preview['id']}.mp4").unlink(missing_ok=True)
        updated = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return {"job": serialize_job(updated)}




def _autonomous_music_selection(
    db: sqlite3.Connection,
    job_id: str,
    plan: dict[str, Any],
    settings: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    if not settings.get("music_enabled", True):
        return {"enabled": False, "segments": [], "selection_method": "disabled"}, None

    rows = db.execute(
        """
        SELECT track_id, relative_path, file_size, mtime_ns, metadata_json
          FROM music_tracks
         WHERE active=1 AND eligible=1 AND rights_verified=1 AND preview_ready=1
         ORDER BY track_id
        """
    ).fetchall()
    if not rows:
        return {"enabled": True, "segments": [], "selection_method": "autonomous_mood_match"}, (
            "Background music is enabled, but no rights-eligible tracks with ready previews are available"
        )

    creative_text = " ".join([
        str(plan.get("creative_direction", "")),
        str(plan.get("plan_title", "")),
        *[
            " ".join(str(clip.get(key, "")) for key in ("clip_title", "hook", "rationale", "pacing", "sound_design"))
            for clip in plan.get("clips", []) if isinstance(clip, dict)
        ],
    ]).casefold()
    target_platforms = plan.get("target_platforms", [])
    ranked = []
    for row in rows:
        metadata = json.loads(row["metadata_json"])
        allowed_platforms = set(metadata.get("allowed_platforms", [])) if isinstance(metadata, dict) else set()
        if not target_platforms or not set(target_platforms).issubset(allowed_platforms):
            continue
        moods = metadata.get("mood", []) if isinstance(metadata, dict) else []
        score = sum(1 for mood in moods if isinstance(mood, str) and mood.casefold() in creative_text)
        tie_break = hashlib.sha256(f"{job_id}:{row['track_id']}".encode("utf-8")).hexdigest()
        ranked.append((score, tie_break, row, metadata))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    selected = ranked[: min(3, len(ranked))]
    if not selected:
        return {"enabled": True, "segments": [], "selection_method": "autonomous_mood_match"}, (
            "No rights-eligible music tracks cover all selected export platforms"
        )
    try:
        total_duration = float(plan.get("total_edit_duration_seconds", plan.get("total_source_duration_seconds")))
    except (KeyError, TypeError, ValueError):
        return {"enabled": True, "segments": [], "selection_method": "autonomous_mood_match"}, (
            "Creative plan does not contain a valid target duration for music placement"
        )
    if not math.isfinite(total_duration) or total_duration <= 0:
        return {"enabled": True, "segments": [], "selection_method": "autonomous_mood_match"}, (
            "Creative plan duration is invalid for music placement"
        )

    segments = []
    count = len(selected)
    for index, (_score, _tie_break, row, metadata) in enumerate(selected):
        start = total_duration * index / count
        end = total_duration * (index + 1) / count
        segments.append({
            "track_id": row["track_id"],
            "relative_path": row["relative_path"],
            "file_size": int(row["file_size"]),
            "mtime_ns": int(row["mtime_ns"]),
            "title": str(metadata.get("title") or Path(row["relative_path"]).stem)[:160],
            "artist": str(metadata.get("artist") or "Unknown artist")[:160],
            "license_name": str(metadata.get("license_name") or "")[:160],
            "rights_holder": str(metadata.get("rights_holder") or "")[:160],
            "license_url": str(metadata.get("license_url") or "")[:500],
            "attribution": str(metadata.get("attribution") or "")[:500],
            "rights_verified": True,
            "allowed_platforms": list(metadata.get("allowed_platforms") or []),
            "start_seconds": round(start, 3),
            "end_seconds": round(end, 3),
            "source_offset_seconds": 0.0,
            "volume": 0.16,
            "fade_in_seconds": 0.8,
            "fade_out_seconds": 1.0,
        })
    return {
        "enabled": True,
        "selection_method": "autonomous_mood_match_v1",
        "duck_game_audio": True,
        "segments": segments,
    }, None


def _machine_decision_is_current(job: sqlite3.Row) -> bool:
    approved_at = job["creative_plan_machine_approved_at"]
    raw_decision = job["creative_plan_machine_decision_json"]
    raw_plan = job["creative_plan_json"]
    if not approved_at or not raw_decision or not raw_plan:
        return False
    try:
        decision = json.loads(raw_decision)
        record = json.loads(raw_plan)
    except (TypeError, json.JSONDecodeError):
        return False
    if not isinstance(decision, dict) or decision.get("decision") != "approved":
        return False
    if decision.get("plan_updated_at") != job["creative_plan_updated_at"]:
        return False
    canonical = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return decision.get("plan_sha256") == digest


def advance_autonomous_workflow(payload: AutonomousAdvanceRequest) -> dict[str, Any]:
    with connect_db() as db:
        settings = read_settings(db)
        if settings.get("production_mode") != "autonomous":
            return {"status": "disabled", "message": "Production mode is not fully autonomous"}
        worker = db.execute(
            "SELECT status, last_seen FROM workers WHERE id=?", (payload.worker_id,)
        ).fetchone()
        stale_before = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        if not worker or worker["status"] != "online" or worker["last_seen"] < stale_before:
            raise HTTPException(status_code=409, detail="Worker must send a recent heartbeat before autonomous execution")

        waiting = db.execute(
            """
            SELECT * FROM jobs
             WHERE status='analyzed' AND autonomous_status='approved_waiting_render'
               AND claimed_by=?
             ORDER BY created_at ASC LIMIT 1
            """,
            (payload.worker_id,),
        ).fetchone()
        if waiting and RENDERING_ENABLED:
            job_id = waiting["id"]
            analysis_json = waiting["analysis_json"]
            expected_plan_updated_at = waiting["creative_plan_updated_at"]
            should_plan = False
        else:
            job_id = None
            should_plan = True
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            lease_expires = (now_dt + timedelta(minutes=5)).isoformat()
            db.execute("BEGIN IMMEDIATE")
            candidate = db.execute(
                """
                SELECT * FROM jobs
                 WHERE status='analyzed' AND autonomous_status IN ('pending','planning')
                   AND claimed_by=?
                   AND (autonomous_status='pending'
                        OR autonomous_lease_expires_at IS NULL
                        OR autonomous_lease_expires_at<=?)
                 ORDER BY created_at ASC LIMIT 1
                """,
                (payload.worker_id, now),
            ).fetchone()
            if candidate is None:
                return {"status": "idle", "message": "No analyzed recordings require autonomous planning"}
            updated = db.execute(
                """
                UPDATE jobs
                   SET autonomous_status='planning', autonomous_attempt_count=autonomous_attempt_count+1,
                       autonomous_error=NULL, autonomous_claimed_by=?, autonomous_lease_expires_at=?,
                       autonomous_started_at=?, updated_at=?
                 WHERE id=? AND status='analyzed'
                   AND (autonomous_status='pending' OR autonomous_lease_expires_at IS NULL
                        OR autonomous_lease_expires_at<=?)
                """,
                (payload.worker_id, lease_expires, now, now, candidate["id"], now),
            )
            if updated.rowcount != 1:
                return {"status": "idle", "message": "Another worker claimed the autonomous job"}
            job_id = candidate["id"]
            analysis_json = candidate["analysis_json"]
            expected_plan_updated_at = candidate["creative_plan_updated_at"]
            db.commit()

    try:
        with connect_db() as db:
            current = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not current or current["claimed_by"] != payload.worker_id:
                raise HTTPException(status_code=409, detail="Autonomous job ownership changed")
            if not should_plan:
                if not _machine_decision_is_current(current):
                    raise HTTPException(status_code=409, detail="Stored machine approval no longer matches the edit plan")
                if not RENDERING_ENABLED:
                    return {"status": "approved_waiting_render", "job_id": job_id,
                            "message": "Machine-approved plan is waiting for the server rendering safety lock"}
            else:
                original_analysis_json = current["analysis_json"]
                analysis_report = json.loads(original_analysis_json or "{}")
                settings = read_settings(db)
                plan_record = generate_edit_plan(
                    api_key=os.getenv("OPENROUTER_API_KEY", ""),
                    model=os.getenv("OPENROUTER_MODEL", "openrouter/auto"),
                    analysis_report=analysis_report,
                    settings=settings,
                )
                unqualified = _unqualified_pov_candidate_ids(
                    plan_record.get("plan", {}) if isinstance(plan_record, dict) else {},
                    analysis_report,
                )
                if unqualified:
                    raise CreativeDirectorError(
                        "Autonomous production requires verified POV-qualified footage for every selected clip; "
                        "unqualified candidate(s): " + ", ".join(unqualified[:8])
                    )
                music_selection, music_error = _autonomous_music_selection(
                    db, job_id, plan_record["plan"], settings
                )
                plan_record["plan"]["music_selection"] = music_selection
                if music_error:
                    raise CreativeDirectorError(music_error)
                # The plan enters the database only after all machine checks below pass.
                plan_record["plan"]["approval_mode"] = "autonomous_machine"
                plan_record["plan"]["human_approval_required"] = False
                plan_record["plan"]["approval_required"] = False
                plan_record["plan"]["approval_status"] = "machine_approved"
                approval_notes = plan_record["plan"].setdefault("review_notes", [])
                approval_notes.append(
                    "Machine approval was recorded separately from human review. "
                    "Final rendering remains controlled by the server safety lock."
                )
                plan_json = json.dumps(plan_record, ensure_ascii=False, separators=(",", ":"))
                plan_updated_at = utc_now()
                plan_digest = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()
                decision = {
                    "decision": "approved",
                    "decision_by": "playframe-autonomous-policy-v1",
                    "decision_at": plan_updated_at,
                    "plan_updated_at": plan_updated_at,
                    "plan_sha256": plan_digest,
                    "candidate_ids": [clip["candidate_id"] for clip in plan_record["plan"]["clips"]],
                    "music_track_ids": [item["track_id"] for item in music_selection.get("segments", [])],
                    "checks": {
                        "schema_validated": True,
                        "candidate_timecodes_grounded": True,
                        "runtime_policy_validated": True,
                        "evidence_quality_validated": True,
                        "pov_qualification_validated": True,
                        "music_rights_eligible": not music_selection.get("enabled") or bool(music_selection.get("segments")),
                        "human_review_bypassed": True,
                    },
                }
                with connect_db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    latest = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                    if (
                        not latest
                        or latest["status"] != "analyzed"
                        or latest["claimed_by"] != payload.worker_id
                        or latest["autonomous_status"] != "planning"
                        or latest["analysis_json"] != original_analysis_json
                    ):
                        raise HTTPException(status_code=409, detail="Analysis or autonomous ownership changed while planning")
                    db.execute(
                        """
                        UPDATE jobs
                           SET creative_plan_json=?, creative_plan_updated_at=?,
                               creative_plan_approval='pending', creative_plan_reviewed_json='[]',
                               creative_plan_approved_at=NULL,
                               creative_plan_machine_approved_at=?, creative_plan_machine_decision_json=?,
                               autonomous_status='approved_waiting_render', autonomous_error=NULL,
                               autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                               message='Autonomous plan validated and machine-approved; waiting for render gate',
                               updated_at=?
                         WHERE id=?
                        """,
                        (plan_json, plan_updated_at, plan_updated_at,
                         json.dumps(decision, ensure_ascii=False, separators=(",", ":")),
                         plan_updated_at, job_id),
                    )
            if not RENDERING_ENABLED:
                return {"status": "approved_waiting_render", "job_id": job_id,
                        "message": "Machine-approved plan is waiting for the server rendering safety lock"}
        render_result = request_job_render(job_id)
        with connect_db() as db:
            db.execute(
                """
                UPDATE jobs SET autonomous_status='render_queued',
                    message='Autonomous render queued by machine approval', updated_at=?
                 WHERE id=?
                """,
                (utc_now(), job_id),
            )
        return {"status": "render_queued", "job_id": job_id, "render": render_result["render"]}
    except (CreativeDirectorError, HTTPException) as exc:
        detail = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        should_notify = False
        with connect_db() as db:
            failed_job = db.execute(
                "SELECT autonomous_attempt_count FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            failed_attempt = int(failed_job["autonomous_attempt_count"] or 1) if failed_job else 1
            changed = db.execute(
                """
                UPDATE jobs SET autonomous_status='failed', autonomous_error=?,
                    autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                    message='Autonomous workflow stopped safely', updated_at=?
                 WHERE id=? AND (autonomous_claimed_by=? OR autonomous_status='approved_waiting_render')
                """,
                (detail[:500], utc_now(), job_id, payload.worker_id),
            )
            should_notify = changed.rowcount == 1
        if should_notify:
            enqueue_jarvis_notification(
                event_id=f"playframe:{job_id}:autonomous-failed:{failed_attempt}",
                status="failed",
                title="Preparation failed",
                text="Sir, there was an issue preparing a video. The editor dashboard has the details.",
                job_id=job_id,
            )
        if isinstance(exc, HTTPException):
            raise
        return {"status": "failed", "job_id": job_id, "error": detail[:500]}
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        should_notify = False
        with connect_db() as db:
            failed_job = db.execute(
                "SELECT autonomous_attempt_count FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            failed_attempt = int(failed_job["autonomous_attempt_count"] or 1) if failed_job else 1
            changed = db.execute(
                """
                UPDATE jobs SET autonomous_status='failed', autonomous_error=?,
                    autonomous_claimed_by=NULL, autonomous_lease_expires_at=NULL,
                    message='Autonomous workflow stopped safely', updated_at=?
                 WHERE id=? AND (autonomous_claimed_by=? OR autonomous_status='approved_waiting_render')
                """,
                (detail[:500], utc_now(), job_id, payload.worker_id),
            )
            should_notify = changed.rowcount == 1
        if should_notify:
            enqueue_jarvis_notification(
                event_id=f"playframe:{job_id}:autonomous-failed:{failed_attempt}",
                status="failed",
                title="Preparation failed",
                text="Sir, there was an issue preparing a video. The editor dashboard has the details.",
                job_id=job_id,
            )
        return {"status": "failed", "job_id": job_id, "error": detail[:500]}


def _unqualified_pov_candidate_ids(
    plan: dict[str, Any],
    analysis: dict[str, Any],
) -> list[str]:
    """Return every planned cut without a verified, high-confidence POV qualification."""
    clips = plan.get("clips")
    candidates = analysis.get("candidates")
    if not isinstance(clips, list) or not isinstance(candidates, list):
        return ["<invalid-plan-or-analysis>"]

    candidate_by_id = {
        item.get("candidate_id"): item
        for item in candidates
        if isinstance(item, dict) and isinstance(item.get("candidate_id"), str)
    }
    unqualified: list[str] = []
    for clip in clips:
        if not isinstance(clip, dict):
            unqualified.append("<invalid-clip>")
            continue
        candidate_id = str(clip.get("candidate_id") or "<missing-candidate-id>")
        candidate = candidate_by_id.get(candidate_id)
        pov = candidate.get("pov_assessment") if isinstance(candidate, dict) else None
        if not isinstance(pov, dict):
            unqualified.append(candidate_id)
            continue
        try:
            score = float(pov.get("score"))
            confidence = float(pov.get("confidence"))
        except (TypeError, ValueError):
            unqualified.append(candidate_id)
            continue
        if (
            pov.get("status") != "evaluated"
            or pov.get("verdict") != "qualified"
            or pov.get("classification") not in {"direct_combat", "relevant_setup"}
            or not math.isfinite(score)
            or score < 65
            or not math.isfinite(confidence)
            or confidence < 0.65
        ):
            unqualified.append(candidate_id)
            continue
    return unqualified


def creative_plan_matches_runtime_policy(plan: dict[str, Any], settings: dict[str, Any]) -> bool:
    """Ensure a saved plan still conforms to the currently selected review runtime."""
    try:
        target = int(str(settings.get("target_duration", "60")))
    except (TypeError, ValueError):
        return False
    if target not in {45, 60} or plan.get("target_duration_seconds") != target:
        return False

    clips = plan.get("clips")
    if not isinstance(clips, list) or not clips:
        return False

    durations: list[float] = []
    for clip in clips:
        if not isinstance(clip, dict):
            return False
        try:
            duration = float(clip["source_end_seconds"]) - float(clip["source_start_seconds"])
        except (KeyError, TypeError, ValueError):
            return False
        if not 4.0 <= duration <= 18.0:
            return False
        durations.append(duration)

    total = sum(durations)
    minimum_total = target * 0.8
    return minimum_total <= total <= target + 0.5


@app.post("/api/jobs/{job_id}/creative-plan/approval")
def update_job_creative_plan_approval(
    job_id: str, payload: CreativePlanApprovalRequest
) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] != "analyzed" or not job["creative_plan_json"]:
            raise HTTPException(status_code=409, detail="Only a saved plan on an analyzed job can be reviewed")
        try:
            record = json.loads(job["creative_plan_json"])
            plan = record.get("plan", {})
            clips = plan.get("clips", [])
        except (TypeError, json.JSONDecodeError, AttributeError):
            raise HTTPException(status_code=409, detail="The saved creative plan is unreadable")
        candidate_ids = [
            str(clip.get("candidate_id"))
            for clip in clips
            if isinstance(clip, dict) and clip.get("candidate_id")
        ]
        if not candidate_ids or len(candidate_ids) != len(clips):
            raise HTTPException(status_code=409, detail="The saved plan has no valid clip sequence")
        settings = read_settings(db)
        if payload.decision == "approved" and not creative_plan_matches_runtime_policy(plan, settings):
            raise HTTPException(
                status_code=409,
                detail="This draft predates the current short-form runtime rules; regenerate it before approval",
            )

        candidate_id_set = set(candidate_ids)
        reviewed_ids = payload.reviewed_candidate_ids
        if len(reviewed_ids) != len(set(reviewed_ids)) or not set(reviewed_ids).issubset(candidate_id_set):
            raise HTTPException(
                status_code=422,
                detail="Review acknowledgement contains duplicate or unknown candidate IDs",
            )

        if payload.decision == "approved":
            if job["creative_plan_approval"] == "rejected":
                raise HTTPException(
                    status_code=409,
                    detail="This plan was rejected; generate a revised draft before approving it",
                )
            if len(reviewed_ids) != len(candidate_ids) or set(reviewed_ids) != candidate_id_set:
                raise HTTPException(
                    status_code=422,
                    detail="Review every proposed clip and confirm each candidate before approval",
                )
            ready = {
                row["candidate_id"]
                for row in db.execute(
                    """
                    SELECT candidate_id FROM preview_requests
                     WHERE job_id=? AND plan_updated_at=? AND status='ready'
                    """,
                    (job_id, job["creative_plan_updated_at"]),
                ).fetchall()
            }
            missing = sorted(set(candidate_ids) - ready)
            if missing:
                raise HTTPException(
                    status_code=409,
                    detail="Generate source previews for every proposed clip before approval: " + ", ".join(missing),
                )
            approval = "approved"
            approved_at = job["creative_plan_approved_at"] if job["creative_plan_approval"] == "approved" else now
        else:
            approval = "rejected"
            approved_at = None

        if approval == "rejected":
            db.execute(
                """
                UPDATE render_requests
                   SET status='stale', lease_expires_at=NULL,
                       message='Creative plan approval was withdrawn', updated_at=?
                 WHERE job_id=? AND status IN ('queued', 'rendering', 'publishing')
                """,
                (now, job_id),
            )
        db.execute(
            """
            UPDATE jobs
               SET creative_plan_approval=?, creative_plan_reviewed_json=?,
                   creative_plan_approved_at=?, creative_plan_machine_approved_at=NULL,
                   creative_plan_machine_decision_json=NULL, autonomous_status='manual',
                   autonomous_error=NULL, autonomous_claimed_by=NULL,
                   autonomous_lease_expires_at=NULL, updated_at=?
             WHERE id=? AND status='analyzed'
            """,
            (
                approval,
                json.dumps([candidate_id for candidate_id in candidate_ids if candidate_id in set(reviewed_ids)]),
                approved_at,
                now,
                job_id,
            ),
        )
        updated = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return {"job": serialize_job(updated)}


@app.post("/api/jobs/{job_id}/creative-plan/captions")
def update_job_creative_plan_captions(
    job_id: str, payload: CreativePlanCaptionsUpdate
) -> dict[str, Any]:
    """Update only caption overlays; preserve source-cut acknowledgements and previews."""
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] != "analyzed" or not job["creative_plan_json"]:
            raise HTTPException(status_code=409, detail="Only a saved draft on an analyzed job can be edited")
        if job["creative_plan_updated_at"] != payload.expected_plan_updated_at:
            raise HTTPException(status_code=409, detail="This draft changed; refresh before saving captions")

        active_render = db.execute(
            "SELECT id FROM render_requests WHERE job_id=? AND status IN ('queued','rendering','publishing') LIMIT 1",
            (job_id,),
        ).fetchone()
        if active_render:
            raise HTTPException(status_code=409, detail="Wait for the active render to finish before editing captions")

        try:
            record = json.loads(job["creative_plan_json"])
            plan = record.get("plan", {})
            clips = plan.get("clips", [])
        except (TypeError, json.JSONDecodeError, AttributeError):
            raise HTTPException(status_code=409, detail="The saved creative plan is unreadable")
        if not isinstance(clips, list) or not clips:
            raise HTTPException(status_code=409, detail="The saved creative plan has no editable clips")

        clip_by_id = {
            str(clip.get("candidate_id")): clip
            for clip in clips
            if isinstance(clip, dict) and clip.get("candidate_id")
        }
        submitted_ids = [item.candidate_id for item in payload.captions]
        if len(submitted_ids) != len(set(submitted_ids)):
            raise HTTPException(status_code=422, detail="Caption updates contain duplicate candidate IDs")

        changes: dict[str, str] = {}
        for item in payload.captions:
            clip = clip_by_id.get(item.candidate_id)
            if clip is None:
                raise HTTPException(status_code=404, detail=f"Candidate {item.candidate_id} is not part of the current draft")
            caption = re.sub(r"[\x00-\x1f\x7f]", " ", item.caption_overlay)
            caption = re.sub(r"\s+", " ", caption).strip()
            if len(caption) > 180:
                raise HTTPException(status_code=422, detail="Caption overlay must be 180 characters or fewer")
            changes[item.candidate_id] = caption

        changed = False
        for candidate_id, caption in changes.items():
            if str(clip_by_id[candidate_id].get("caption_overlay", "")) != caption:
                clip_by_id[candidate_id]["caption_overlay"] = caption
                changed = True
        if not changed:
            return {"job": serialize_job(job), "captions_changed": False}

        old_version = job["creative_plan_updated_at"]
        record["edited_at"] = now
        new_version = now
        db.execute(
            """
            UPDATE preview_requests
               SET plan_updated_at=?, updated_at=?
             WHERE job_id=? AND plan_updated_at=?
            """,
            (new_version, now, job_id, old_version),
        )
        db.execute(
            """
            UPDATE jobs
               SET creative_plan_json=?, creative_plan_updated_at=?,
                   creative_plan_approval='pending', creative_plan_approved_at=NULL,
                   creative_plan_machine_approved_at=NULL, creative_plan_machine_decision_json=NULL,
                   autonomous_status='idle', autonomous_error=NULL,
                   updated_at=?
             WHERE id=? AND status='analyzed' AND creative_plan_updated_at=?
            """,
            (
                json.dumps(record, ensure_ascii=False, separators=(",", ":")),
                new_version,
                now,
                job_id,
                old_version,
            ),
        )
        updated = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return {"job": serialize_job(updated), "captions_changed": True}


@app.post("/api/jobs/{job_id}/previews")
def request_job_clip_preview(job_id: str, payload: PreviewRequestPayload) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] != "analyzed" or not job["creative_plan_json"]:
            raise HTTPException(status_code=409, detail="Generate a creative plan before requesting source previews")
        try:
            record = json.loads(job["creative_plan_json"])
            plan = record.get("plan", {})
            clips = plan.get("clips", [])
        except (TypeError, json.JSONDecodeError, AttributeError):
            raise HTTPException(status_code=409, detail="The saved creative plan is unreadable")
        if not isinstance(clips, list) or not creative_plan_matches_runtime_policy(plan, read_settings(db)):
            raise HTTPException(
                status_code=409,
                detail="This draft predates the current short-form runtime rules; regenerate it before requesting previews",
            )
        clip = next(
            (item for item in clips if isinstance(item, dict) and item.get("candidate_id") == payload.candidate_id),
            None,
        )
        if not clip:
            raise HTTPException(status_code=404, detail="Candidate is not part of the current creative plan")
        plan_updated_at = job["creative_plan_updated_at"] or ""
        existing = db.execute(
            """
            SELECT * FROM preview_requests
             WHERE job_id=? AND candidate_id=? AND plan_updated_at=?
             ORDER BY created_at DESC LIMIT 1
            """,
            (job_id, payload.candidate_id, plan_updated_at),
        ).fetchone()
        if existing and existing["status"] in {"queued", "building", "ready"}:
            return {"preview": dict(existing)}
        if existing:
            db.execute(
                """
                UPDATE preview_requests
                   SET status='queued', claimed_by=NULL, lease_expires_at=NULL,
                       error=NULL, updated_at=?
                 WHERE id=?
                """,
                (now, existing["id"]),
            )
            preview_id = existing["id"]
        else:
            preview_id = uuid.uuid4().hex
            db.execute(
                """
                INSERT INTO preview_requests(
                    id, job_id, candidate_id, source_start_seconds, source_end_seconds,
                    plan_updated_at, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    preview_id, job_id, payload.candidate_id,
                    float(clip["source_start_seconds"]), float(clip["source_end_seconds"]),
                    plan_updated_at, now, now,
                ),
            )
        row = db.execute("SELECT * FROM preview_requests WHERE id=?", (preview_id,)).fetchone()
        return {"preview": dict(row)}


def claim_next_preview(payload: WorkerPreviewClaimRequest) -> dict[str, Any] | None:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    lease_expires = (now_dt + timedelta(seconds=180)).isoformat()
    stale_before = (now_dt - timedelta(seconds=90)).isoformat()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        worker = db.execute(
            "SELECT status, last_seen FROM workers WHERE id=?", (payload.worker_id,)
        ).fetchone()
        if not worker or worker["status"] != "online" or worker["last_seen"] < stale_before:
            raise HTTPException(status_code=409, detail="Worker must send a recent heartbeat before claiming previews")
        db.execute(
            """
            UPDATE preview_requests
               SET status='queued', claimed_by=NULL, lease_expires_at=NULL, updated_at=?
             WHERE status='building' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
            """,
            (now, now),
        )
        row = db.execute(
            """
            SELECT p.*, j.staged_path, j.source_size, j.source_sha256
              FROM preview_requests p
              JOIN jobs j ON j.id=p.job_id
             WHERE p.status='queued'
               AND j.status='analyzed'
               AND j.claimed_by=?
               AND j.staged_path IS NOT NULL
               AND j.creative_plan_updated_at=p.plan_updated_at
             ORDER BY p.created_at ASC, p.id ASC
             LIMIT 1
            """,
            (payload.worker_id,),
        ).fetchone()
        if row is None:
            return None
        db.execute(
            """
            UPDATE preview_requests
               SET status='building', claimed_by=?, lease_expires_at=?, updated_at=?
             WHERE id=? AND status='queued'
            """,
            (payload.worker_id, lease_expires, now, row["id"]),
        )
        result = dict(row)
        result["status"] = "building"
        result["claimed_by"] = payload.worker_id
        result["lease_expires_at"] = lease_expires
        return result


def save_preview_bytes(preview_id: str, worker_id: str, content: bytes) -> dict[str, Any]:
    if len(preview_id) != 32 or any(ch not in "0123456789abcdef" for ch in preview_id):
        raise HTTPException(status_code=404, detail="Preview not found")
    if len(content) < 16 or len(content) > MAX_PREVIEW_BYTES or content[4:8] != b"ftyp":
        raise HTTPException(status_code=413 if len(content) > MAX_PREVIEW_BYTES else 422,
                            detail="Preview must be a valid MP4 under 16 MiB")
    now = utc_now()
    with connect_db() as db:
        row = db.execute(
            """
            SELECT p.*, j.creative_plan_updated_at
              FROM preview_requests p JOIN jobs j ON j.id=p.job_id
             WHERE p.id=?
            """,
            (preview_id,),
        ).fetchone()
        if (
            not row or row["status"] != "building" or row["claimed_by"] != worker_id
            or not row["lease_expires_at"] or row["lease_expires_at"] <= now
            or row["plan_updated_at"] != row["creative_plan_updated_at"]
        ):
            raise HTTPException(status_code=409, detail="Preview request is no longer leased to this worker")
        PREVIEW_ROOT.mkdir(parents=True, exist_ok=True)
        destination = PREVIEW_ROOT / f"{preview_id}.mp4"
        temporary = PREVIEW_ROOT / f"{preview_id}.mp4.part"
        temporary.write_bytes(content)
        os.replace(temporary, destination)
        db.execute(
            "UPDATE preview_requests SET status='ready', lease_expires_at=NULL, error=NULL, updated_at=? WHERE id=?",
            (now, preview_id),
        )
        return {"id": preview_id, "status": "ready", "file_url": f"/api/previews/{preview_id}/file"}


def fail_preview_request(preview_id: str, payload: WorkerPreviewFailureRequest) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        row = db.execute(
            "SELECT * FROM preview_requests WHERE id=?", (preview_id,)
        ).fetchone()
        if not row or row["status"] != "building" or row["claimed_by"] != payload.worker_id:
            raise HTTPException(status_code=409, detail="Preview request is no longer leased to this worker")
        db.execute(
            """
            UPDATE preview_requests
               SET status='failed', error=?, lease_expires_at=NULL, updated_at=?
             WHERE id=? AND claimed_by=?
            """,
            (payload.error[:500], now, preview_id, payload.worker_id),
        )
        return {"id": preview_id, "status": "failed"}


@app.get("/api/previews/{preview_id}")
def get_preview_status(preview_id: str) -> dict[str, Any]:
    with connect_db() as db:
        row = db.execute(
            "SELECT id, job_id, candidate_id, status, error, updated_at FROM preview_requests WHERE id=?",
            (preview_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Preview not found")
        result = dict(row)
        if result["status"] == "ready":
            result["file_url"] = f"/api/previews/{preview_id}/file"
        return {"preview": result}


@app.get("/api/previews/{preview_id}/file")
def get_preview_file(preview_id: str):
    if len(preview_id) != 32 or any(ch not in "0123456789abcdef" for ch in preview_id):
        raise HTTPException(status_code=404, detail="Preview not found")
    with connect_db() as db:
        row = db.execute(
            "SELECT status FROM preview_requests WHERE id=?", (preview_id,)
        ).fetchone()
    if not row or row["status"] != "ready":
        raise HTTPException(status_code=404, detail="Preview is not ready")
    path = PREVIEW_ROOT / f"{preview_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Preview file is missing")
    return FileResponse(
        path,
        media_type="video/mp4",
        headers={"Cache-Control": "private, no-store"},
    )


@app.post("/api/previews/claim", dependencies=[Depends(require_worker)])
def claim_preview(payload: WorkerPreviewClaimRequest) -> dict[str, Any]:
    return {"preview": claim_next_preview(payload)}


@app.post("/api/previews/{preview_id}/complete", dependencies=[Depends(require_worker)])
async def complete_preview(preview_id: str, worker_id: str, request: Request) -> dict[str, Any]:
    raw_length = request.headers.get("content-length")
    if raw_length:
        try:
            if int(raw_length) > MAX_PREVIEW_BYTES:
                raise HTTPException(status_code=413, detail="Preview exceeds the 16 MiB upload limit")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header") from exc
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > MAX_PREVIEW_BYTES:
            raise HTTPException(status_code=413, detail="Preview exceeds the 16 MiB upload limit")
    return save_preview_bytes(preview_id, worker_id, bytes(content))


@app.post("/api/previews/{preview_id}/fail", dependencies=[Depends(require_worker)])
def report_preview_failure(
    preview_id: str, payload: WorkerPreviewFailureRequest
) -> dict[str, Any]:
    return fail_preview_request(preview_id, payload)


def validate_approved_render_plan(
    job: sqlite3.Row,
    db: sqlite3.Connection,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Re-check every approval condition at queue time and immediately before claim."""
    if job["status"] != "analyzed" or not job["creative_plan_json"]:
        raise HTTPException(status_code=409, detail="Only an analyzed job with a saved edit plan can be rendered")
    try:
        record = json.loads(job["creative_plan_json"])
        plan = record.get("plan")
        analysis = json.loads(job["analysis_json"] or "{}")
        reviewed_ids = json.loads(job["creative_plan_reviewed_json"] or "[]")
    except (TypeError, json.JSONDecodeError, AttributeError) as exc:
        raise HTTPException(status_code=409, detail="The approved edit plan or analysis is unreadable") from exc
    if not isinstance(record, dict) or not isinstance(plan, dict):
        raise HTTPException(status_code=409, detail="The approved edit plan is invalid")
    if record.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise HTTPException(
            status_code=409,
            detail="The approved draft predates the creative-effects schema; regenerate and review the updated plan",
        )

    settings = read_settings(db)
    if not creative_plan_matches_runtime_policy(plan, settings):
        raise HTTPException(status_code=409, detail="The approved plan no longer matches the selected runtime; regenerate and review it")
    clips = plan.get("clips")
    candidates = analysis.get("candidates") if isinstance(analysis, dict) else None
    if not isinstance(clips, list) or not isinstance(candidates, list) or not clips:
        raise HTTPException(status_code=409, detail="The approved plan has no valid source cuts")
    candidate_by_id = {
        item.get("candidate_id"): item
        for item in candidates
        if isinstance(item, dict) and isinstance(item.get("candidate_id"), str)
    }
    candidate_ids: list[str] = []
    for clip in clips:
        if not isinstance(clip, dict):
            raise HTTPException(status_code=409, detail="The approved plan contains an invalid cut")
        if clip.get("visual_effect") not in {"clean", "punch", "cinematic"}:
            raise HTTPException(status_code=409, detail="The approved plan contains an unsupported visual effect")
        if clip.get("transition_effect") not in {"cut", "crossfade", "flash", "wipe", "dip_to_black"}:
            raise HTTPException(status_code=409, detail="The approved plan contains an unsupported transition effect")
        candidate_id = str(clip.get("candidate_id") or "")
        if not candidate_id or candidate_id in candidate_ids:
            raise HTTPException(status_code=409, detail="The approved plan contains missing or duplicate candidate IDs")
        candidate = candidate_by_id.get(candidate_id)
        if candidate is None:
            raise HTTPException(status_code=409, detail=f"Approved cut {candidate_id} is not present in the saved analysis")
        try:
            start = float(clip["source_start_seconds"])
            end = float(clip["source_end_seconds"])
            candidate_start = float(candidate["start_seconds"])
            candidate_end = float(candidate["end_seconds"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=f"Approved cut {candidate_id} has invalid timecodes") from exc
        if not all(math.isfinite(value) for value in (start, end, candidate_start, candidate_end)):
            raise HTTPException(status_code=409, detail=f"Approved cut {candidate_id} has non-finite timecodes")
        if start < candidate_start - 0.15 or end > candidate_end + 0.15 or end <= start:
            raise HTTPException(status_code=409, detail=f"Approved cut {candidate_id} is outside its detected source window")
        candidate_ids.append(candidate_id)

    human_approved = job["creative_plan_approval"] == "approved" and bool(job["creative_plan_approved_at"])
    machine_approved = read_settings(db).get("production_mode") == "autonomous" and _machine_decision_is_current(job)
    if not human_approved and not machine_approved:
        raise HTTPException(status_code=409, detail="The current edit plan has neither a valid human nor machine approval")

    if human_approved:
        if (
            not isinstance(reviewed_ids, list)
            or not all(isinstance(item, str) for item in reviewed_ids)
            or set(reviewed_ids) != set(candidate_ids)
            or len(reviewed_ids) != len(candidate_ids)
        ):
            raise HTTPException(status_code=409, detail="Every human-approved cut must have a persisted reviewer acknowledgement")
        # A completed, verified export proves that this exact approved plan
        # already passed source-preview review. Those review proxies are temporary
        # and are deleted after export, so an explicit rerender of the unchanged
        # approved plan must not require regenerating them.
        prior_verified_export = db.execute(
            """
            SELECT 1
              FROM render_requests
             WHERE job_id=? AND plan_updated_at=? AND plan_json=?
               AND approval_source='human' AND approved_at=? AND status='completed'
             LIMIT 1
            """,
            (
                job["id"],
                job["creative_plan_updated_at"],
                job["creative_plan_json"],
                job["creative_plan_approved_at"],
            ),
        ).fetchone()
        if not prior_verified_export:
            ready_ids = {
                row["candidate_id"]
                for row in db.execute(
                    "SELECT candidate_id FROM preview_requests WHERE job_id=? AND plan_updated_at=? AND status='ready'",
                    (job["id"], job["creative_plan_updated_at"]),
                ).fetchall()
            }
            if not set(candidate_ids).issubset(ready_ids):
                raise HTTPException(status_code=409, detail="Every human-approved cut must have a ready source preview")
    else:
        unqualified = _unqualified_pov_candidate_ids(plan, analysis)
        if unqualified:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Machine-approved rendering requires current POV-qualified evidence for every selected clip; "
                    "unqualified candidate(s): " + ", ".join(unqualified[:8])
                    + ". Re-run footage analysis and generate a new autonomous plan."
                ),
            )
        music = plan.get("music_selection", {})
        settings = read_settings(db)
        if settings.get("music_enabled", True):
            segments = music.get("segments") if isinstance(music, dict) else None
            if not isinstance(segments, list) or not segments:
                raise HTTPException(status_code=409, detail="Autonomous plan has no eligible music selection")
            if not music.get("enabled"):
                raise HTTPException(status_code=409, detail="Music is enabled but the autonomous plan has music disabled")
            seen_music_ids: set[str] = set()
            for segment in segments:
                if not isinstance(segment, dict):
                    raise HTTPException(status_code=409, detail="Autonomous music selection is invalid")
                track_id = str(segment.get("track_id") or "")
                if not track_id or track_id in seen_music_ids:
                    raise HTTPException(status_code=409, detail="Autonomous music selection repeats or omits a track")
                seen_music_ids.add(track_id)
                track = db.execute(
                    "SELECT * FROM music_tracks WHERE track_id=? AND active=1 AND eligible=1 AND rights_verified=1 AND preview_ready=1",
                    (track_id,),
                ).fetchone()
                if (
                    not track
                    or track["relative_path"] != segment.get("relative_path")
                    or int(track["file_size"]) != int(segment.get("file_size", -1))
                    or int(track["mtime_ns"]) != int(segment.get("mtime_ns", -1))
                ):
                    raise HTTPException(status_code=409, detail="Autonomous music track is no longer rights-eligible or has changed")
                metadata = json.loads(track["metadata_json"])
                if not set(metadata.get("allowed_platforms", [])).issuperset(plan.get("target_platforms", [])):
                    raise HTTPException(status_code=409, detail="A selected music license does not cover every selected export platform")
        elif isinstance(music, dict) and music.get("enabled"):
            raise HTTPException(status_code=409, detail="Music is disabled in Production settings but the saved plan includes music")
        decision = json.loads(job["creative_plan_machine_decision_json"])
        if decision.get("plan_sha256") != hashlib.sha256(
            json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest():
            raise HTTPException(status_code=409, detail="Machine approval digest does not match the current edit plan")
    if not job["staged_path"] or not job["source_sha256"] or int(job["source_size"] or 0) <= 0:
        raise HTTPException(status_code=409, detail="The verified local source staging record is missing")
    if not isinstance(plan.get("target_platforms"), list) or not plan["target_platforms"]:
        raise HTTPException(status_code=409, detail="The approved plan has no output platform")
    if plan.get("output_resolution") not in {"1080x1920", "720x1280"}:
        raise HTTPException(status_code=409, detail="The approved plan has an unsupported output resolution")
    return record, plan, candidate_ids


def serialize_render_claim(row: sqlite3.Row, plan_record: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    result["plan"] = plan_record["plan"]
    result.pop("plan_json", None)
    result.pop("output_manifest_json", None)
    return result


def request_job_render(job_id: str, *, force: bool = False) -> dict[str, Any]:
    if not RENDERING_ENABLED:
        raise HTTPException(status_code=503, detail="Final rendering is disabled by server configuration")
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        record, _plan, _candidate_ids = validate_approved_render_plan(job, db)
        approval_source = "human" if job["creative_plan_approval"] == "approved" else "machine"
        approved_at = job["creative_plan_approved_at"] if approval_source == "human" else job["creative_plan_machine_approved_at"]
        existing = db.execute(
            """
            SELECT * FROM render_requests
             WHERE job_id=? AND plan_updated_at=?
             ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (job_id, job["creative_plan_updated_at"]),
        ).fetchone()
        if existing:
            if existing["status"] == "failed":
                db.execute(
                    """
                    UPDATE render_requests
                       SET status='queued', claimed_by=NULL, lease_expires_at=NULL,
                           progress=0, message='Render retry queued after explicit operator request',
                           output_manifest_json=NULL, error=NULL, updated_at=?, completed_at=NULL
                     WHERE id=?
                    """,
                    (now, existing["id"]),
                )
                result = db.execute("SELECT * FROM render_requests WHERE id=?", (existing["id"],)).fetchone()
                return {"render": serialize_render(result)}
            if existing["status"] == "stale":
                raise HTTPException(status_code=409, detail="This render request is stale; regenerate and approve a new plan")
            if existing["status"] != "completed" or not force:
                return {"render": serialize_render(existing)}
            # An explicit re-render after success creates a new durable export record;
            # the previous output manifest and file remain in the archive.
        render_id = uuid.uuid4().hex
        db.execute(
            """
            INSERT INTO render_requests(
                id, job_id, plan_updated_at, approved_at, approval_source, plan_json,
                status, progress, message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?)
            """,
            (
                render_id, job_id, job["creative_plan_updated_at"],
                approved_at, approval_source,
                json.dumps(record, ensure_ascii=False, separators=(",", ":")),
                "Queued after machine approval" if approval_source == "machine" else "Queued after human approval",
                now, now,
            ),
        )
        row = db.execute("SELECT * FROM render_requests WHERE id=?", (render_id,)).fetchone()
        return {"render": serialize_render(row)}


def claim_next_render(payload: WorkerRenderClaimRequest) -> dict[str, Any] | None:
    if not RENDERING_ENABLED:
        return None
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    stale_before = (now_dt - timedelta(seconds=90)).isoformat()
    lease_expires = (now_dt + timedelta(seconds=RENDER_LEASE_SECONDS)).isoformat()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        worker = db.execute(
            "SELECT status, last_seen FROM workers WHERE id=?", (payload.worker_id,)
        ).fetchone()
        if not worker or worker["status"] != "online" or worker["last_seen"] < stale_before:
            raise HTTPException(status_code=409, detail="Worker must send a recent heartbeat before claiming renders")

        db.execute(
            """
            UPDATE render_requests
               SET status='queued', claimed_by=NULL, lease_expires_at=NULL,
                   progress=0, message='Render lease expired; safely re-queued',
                   output_manifest_json=NULL, updated_at=?
             WHERE status IN ('rendering', 'publishing')
               AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
            """,
            (now, now),
        )

        candidates = db.execute(
            """
            SELECT r.id
              FROM render_requests r
             WHERE r.status='queued'
             ORDER BY r.created_at ASC, r.id ASC
             LIMIT 10
            """
        ).fetchall()
        for candidate_row in candidates:
            row = db.execute("SELECT * FROM render_requests WHERE id=?", (candidate_row["id"],)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
            try:
                if not job or job["claimed_by"] != payload.worker_id:
                    raise HTTPException(status_code=409, detail="Render job is no longer owned by this worker")
                record, _plan, _candidate_ids = validate_approved_render_plan(job, db)
                expected_source = "human" if job["creative_plan_approval"] == "approved" else "machine"
                expected_approval_at = job["creative_plan_approved_at"] if expected_source == "human" else job["creative_plan_machine_approved_at"]
                if (
                    job["creative_plan_json"] != row["plan_json"]
                    or job["creative_plan_updated_at"] != row["plan_updated_at"]
                    or row["approval_source"] != expected_source
                    or row["approved_at"] != expected_approval_at
                ):
                    raise HTTPException(status_code=409, detail="Approval or plan version changed before render claim")
            except HTTPException as exc:
                db.execute(
                    "UPDATE render_requests SET status='stale', message=?, error=?, updated_at=? WHERE id=?",
                    (str(exc.detail)[:500], str(exc.detail)[:500], now, row["id"]),
                )
                continue
            export_version = row["export_version"]
            if not export_version:
                export_version = int(db.execute(
                    """
                    SELECT COALESCE(MAX(r.export_version), 0) + 1
                      FROM render_requests r
                      JOIN jobs j ON j.id=r.job_id
                     WHERE j.source_path=? AND j.source_size=? AND j.source_mtime_ns=?
                       AND r.export_version IS NOT NULL
                    """,
                    (job["source_path"], job["source_size"], job["source_mtime_ns"]),
                ).fetchone()[0])
                db.execute(
                    "UPDATE render_requests SET export_version=? WHERE id=?",
                    (export_version, row["id"]),
                )
            db.execute(
                """
                UPDATE render_requests
                   SET status='rendering', claimed_by=?, lease_expires_at=?,
                       progress=1, message='Claimed by laptop rendering worker',
                       error=NULL, updated_at=?
                 WHERE id=? AND status='queued'
                """,
                (payload.worker_id, lease_expires, now, row["id"]),
            )
            if row["approval_source"] == "machine":
                db.execute(
                    "UPDATE jobs SET autonomous_status='rendering', message='Autonomous render in progress', updated_at=? WHERE id=?",
                    (now, job["id"]),
                )
            claimed = db.execute("SELECT * FROM render_requests WHERE id=?", (row["id"],)).fetchone()
            result = serialize_render_claim(claimed, record)
            result.update({
                "staged_path": job["staged_path"],
                "source_size": job["source_size"],
                "source_sha256": job["source_sha256"],
                "source_path": job["source_path"],
                "output_folder_name": export_directory_name(
                    job["source_path"], job["source_size"], job["source_mtime_ns"]
                ),
                "export_version": int(export_version),
            })
            return result
        return None


def update_render_progress(render_id: str, payload: WorkerRenderProgressRequest) -> dict[str, Any]:
    if not RENDERING_ENABLED:
        raise HTTPException(status_code=503, detail="Final rendering was disabled while this render was active")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    lease_expires = (now_dt + timedelta(seconds=RENDER_LEASE_SECONDS)).isoformat()
    with connect_db() as db:
        row = db.execute("SELECT * FROM render_requests WHERE id=?", (render_id,)).fetchone()
        if (
            not row or row["status"] != "rendering" or row["claimed_by"] != payload.worker_id
            or not row["lease_expires_at"] or row["lease_expires_at"] <= now
        ):
            raise HTTPException(status_code=409, detail="Render request is no longer leased to this worker")
        db.execute(
            "UPDATE workers SET status='online', last_seen=? WHERE id=?",
            (now, payload.worker_id),
        )
        db.execute(
            """
            UPDATE render_requests SET progress=?, message=?, lease_expires_at=?, updated_at=?
             WHERE id=? AND claimed_by=? AND status='rendering'
            """,
            (payload.progress, payload.message[:500], lease_expires, now, render_id, payload.worker_id),
        )
        return {"id": render_id, "status": "rendering", "progress": payload.progress}


def _validate_render_manifest(
    render_id: str,
    manifest: dict[str, Any],
    plan_record: dict[str, Any],
    job: sqlite3.Row,
    export_version: int,
) -> dict[str, Any]:
    relative_text = str(manifest.get("output_file", "")).replace("\\", "/")
    relative = PurePosixPath(relative_text)
    resolution = str(plan_record["plan"].get("output_resolution", ""))
    expected_folder = export_directory_name(
        job["source_path"], job["source_size"], job["source_mtime_ns"]
    )
    expected_name = f"export-v{int(export_version):02d}-{resolution}.mp4"
    if (
        relative.is_absolute()
        or len(relative.parts) != 2
        or relative.parts[0] != expected_folder
        or relative.parts[1] != expected_name
        or any(part in ("", ".", "..") for part in relative.parts)
        or relative.suffix.lower() != ".mp4"
    ):
        raise HTTPException(status_code=422, detail="Final output path must use this recording's safe export folder and assigned version")
    try:
        size_bytes = int(manifest.get("size_bytes", 0))
        duration = float(manifest.get("duration_seconds", 0))
        width = int(manifest.get("width", 0))
        height = int(manifest.get("height", 0))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Render manifest contains invalid media metadata") from exc
    digest = str(manifest.get("sha256", "")).lower()
    resolution = str(plan_record["plan"].get("output_resolution", ""))
    expected_dimensions = {"1080x1920": (1080, 1920), "720x1280": (720, 1280)}.get(resolution)
    expected_platforms = plan_record["plan"].get("target_platforms", [])
    try:
        expected_duration = sum(
            float(clip["source_end_seconds"]) - float(clip["source_start_seconds"])
            for clip in plan_record["plan"].get("clips", [])
        )
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Approved plan has invalid clip durations")
    if (
        size_bytes < 1024 or size_bytes > MAX_RENDER_BYTES
        or not math.isfinite(duration) or duration <= 0
        or not math.isfinite(expected_duration)
        or abs(duration - expected_duration) > max(2.0, expected_duration * 0.04)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or expected_dimensions != (width, height)
        or manifest.get("codec") != "h264"
        or not isinstance(manifest.get("platforms"), list)
        or manifest.get("platforms") != expected_platforms
    ):
        raise HTTPException(status_code=422, detail="Final render manifest failed validation")
    return {
        "output_file": relative.as_posix(),
        "size_bytes": size_bytes,
        "sha256": digest,
        "duration_seconds": round(duration, 3),
        "width": width,
        "height": height,
        "codec": "h264",
        "platforms": expected_platforms,
        "resolution": resolution,
    }


def render_request_matches_current_approval(
    render_row: sqlite3.Row,
    job: sqlite3.Row,
    db: sqlite3.Connection,
) -> bool:
    if (
        job["creative_plan_updated_at"] != render_row["plan_updated_at"]
        or job["creative_plan_json"] != render_row["plan_json"]
    ):
        return False
    try:
        validate_approved_render_plan(job, db)
    except HTTPException:
        return False
    source = "human" if job["creative_plan_approval"] == "approved" else "machine"
    approved_at = job["creative_plan_approved_at"] if source == "human" else job["creative_plan_machine_approved_at"]
    return render_row["approval_source"] == source and render_row["approved_at"] == approved_at


def prepare_render_output(render_id: str, payload: WorkerRenderPreparedRequest) -> dict[str, Any]:
    if not RENDERING_ENABLED:
        raise HTTPException(status_code=503, detail="Final rendering was disabled before output promotion")
    now = utc_now()
    stale_detail: str | None = None
    result: dict[str, Any] | None = None
    completed_preview_ids: list[str] = []
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM render_requests WHERE id=?", (render_id,)).fetchone()
        if (
            not row or row["status"] != "rendering" or row["claimed_by"] != payload.worker_id
            or not row["lease_expires_at"] or row["lease_expires_at"] <= now
        ):
            raise HTTPException(status_code=409, detail="Render request is no longer leased to this worker")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
        if not job or not render_request_matches_current_approval(row, job, db):
            db.execute(
                "UPDATE render_requests SET status='stale', lease_expires_at=NULL, message='Approval changed while rendering', updated_at=? WHERE id=?",
                (now, render_id),
            )
            stale_detail = "Approval changed while rendering; discard this output"
        else:
            try:
                record = json.loads(row["plan_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise HTTPException(status_code=409, detail="Stored render plan is unreadable") from exc
            manifest = _validate_render_manifest(
                render_id, payload.manifest, record, job, int(row["export_version"] or 1)
            )
            db.execute(
                """
                UPDATE render_requests
                   SET status='publishing', progress=98, message='Output staged; worker is promoting it to shared storage',
                       output_manifest_json=?, updated_at=?
                 WHERE id=? AND claimed_by=? AND status='rendering'
                """,
                (json.dumps(manifest, separators=(",", ":")), now, render_id, payload.worker_id),
            )
            result = {"id": render_id, "status": "publishing", "output_file": manifest["output_file"]}
    if stale_detail:
        raise HTTPException(status_code=409, detail=stale_detail)
    if result is None:
        raise HTTPException(status_code=500, detail="Render output could not be prepared")
    return result


def finalize_render_output(render_id: str, payload: WorkerRenderFinalizeRequest) -> dict[str, Any]:
    if not RENDERING_ENABLED:
        raise HTTPException(status_code=503, detail="Final rendering was disabled before completion")
    now = utc_now()
    stale_detail: str | None = None
    result: dict[str, Any] | None = None
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM render_requests WHERE id=?", (render_id,)).fetchone()
        if (
            not row or row["status"] != "publishing" or row["claimed_by"] != payload.worker_id
            or not row["lease_expires_at"] or row["lease_expires_at"] <= now
        ):
            raise HTTPException(status_code=409, detail="Render output is not awaiting finalization by this worker")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
        if not job or not render_request_matches_current_approval(row, job, db):
            db.execute(
                "UPDATE render_requests SET status='stale', lease_expires_at=NULL, message='Approval changed before output finalization', updated_at=? WHERE id=?",
                (now, render_id),
            )
            stale_detail = "Approval changed before output finalization; discard the published file"
        else:
            db.execute(
                """
                UPDATE render_requests
                   SET status='completed', progress=100, message='Final export verified and saved to shared output',
                       lease_expires_at=NULL, completed_at=?, updated_at=?
                 WHERE id=? AND claimed_by=? AND status='publishing'
                """,
                (now, now, render_id, payload.worker_id),
            )
            if row["approval_source"] == "machine":
                db.execute(
                    "UPDATE jobs SET autonomous_status='completed', autonomous_error=NULL, message='Autonomous export verified and saved to shared output', updated_at=? WHERE id=?",
                    (now, row["job_id"]),
                )
            publish_settings = read_settings(db)
            if publish_settings.get("youtube_auto_upload") and publish_settings.get("youtube_connected"):
                publish_job = db.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
                publish_manifest = json.loads(row["output_manifest_json"] or "{}")
                completed_publish_render = db.execute(
                    "SELECT * FROM render_requests WHERE id=?", (render_id,)
                ).fetchone()
                if publish_job and completed_publish_render:
                    _queue_youtube_upload(
                        db, completed_publish_render, publish_job, publish_manifest, now=now
                    )
            completed_preview_ids = [
                preview["id"]
                for preview in db.execute(
                    "SELECT id FROM preview_requests WHERE job_id=?",
                    (row["job_id"],),
                ).fetchall()
            ]
            db.execute(
                """
                UPDATE preview_requests
                   SET status='stale', claimed_by=NULL, lease_expires_at=NULL,
                       error='Source review preview expired after final export completion',
                       updated_at=?
                 WHERE job_id=? AND status!='stale'
                """,
                (now, row["job_id"]),
            )
            updated = db.execute("SELECT * FROM render_requests WHERE id=?", (render_id,)).fetchone()
            result = {"render": serialize_render(updated)}
    if stale_detail:
        raise HTTPException(status_code=409, detail=stale_detail)
    if result is None:
        raise HTTPException(status_code=500, detail="Render output could not be finalized")
    _remove_source_preview_files(completed_preview_ids)
    manifest = json.loads(row["output_manifest_json"] or "{}")
    enqueue_jarvis_notification(
        event_id=(
            f"playframe:{row['job_id']}:{render_id}:completed:"
            f"{hashlib.sha256(now.encode('utf-8')).hexdigest()[:12]}"
        ),
        status="completed",
        title="Export ready",
        text="Sir, a new rendered video has been exported.",
        job_id=row["job_id"],
        render_id=render_id,
        output_file=manifest.get("output_file"),
    )
    return result


def fail_render_request(render_id: str, payload: WorkerRenderFailureRequest) -> dict[str, Any]:
    now = utc_now()
    with connect_db() as db:
        row = db.execute("SELECT * FROM render_requests WHERE id=?", (render_id,)).fetchone()
        if (
            not row or row["status"] not in {"rendering", "publishing"}
            or row["claimed_by"] != payload.worker_id
            or not row["lease_expires_at"] or row["lease_expires_at"] <= now
        ):
            raise HTTPException(status_code=409, detail="Render request is no longer leased to this worker")
        db.execute(
            """
            UPDATE render_requests
               SET status='failed', error=?, message='Rendering failed; source footage remains untouched',
                   lease_expires_at=NULL, updated_at=?
             WHERE id=? AND claimed_by=?
            """,
            (payload.error[:500], now, render_id, payload.worker_id),
        )
        if row["approval_source"] == "machine":
            db.execute(
                "UPDATE jobs SET autonomous_status='failed', autonomous_error=?, message='Autonomous render failed', updated_at=? WHERE id=?",
                (payload.error[:500], now, row["job_id"]),
            )
        result = {"id": render_id, "status": "failed"}
    enqueue_jarvis_notification(
        event_id=(
            f"playframe:{row['job_id']}:{render_id}:failed:"
            f"{hashlib.sha256(now.encode('utf-8')).hexdigest()[:12]}"
        ),
        status="failed",
        title="Export failed",
        text="Sir, a video export has failed. The editor dashboard has the details.",
        job_id=row["job_id"],
        render_id=render_id,
    )
    return result


@app.post("/api/jobs/{job_id}/render")
def create_job_render(job_id: str, force: bool = False) -> dict[str, Any]:
    return request_job_render(job_id, force=force)


@app.post("/api/renders/claim", dependencies=[Depends(require_worker)])
def claim_render(payload: WorkerRenderClaimRequest) -> dict[str, Any]:
    return {"render": claim_next_render(payload)}


@app.post("/api/autonomous/advance", dependencies=[Depends(require_worker)])
def advance_autonomous(payload: AutonomousAdvanceRequest) -> dict[str, Any]:
    return advance_autonomous_workflow(payload)


@app.post("/api/renders/{render_id}/progress", dependencies=[Depends(require_worker)])
def report_render_progress(render_id: str, payload: WorkerRenderProgressRequest) -> dict[str, Any]:
    return update_render_progress(render_id, payload)


@app.post("/api/renders/{render_id}/prepared", dependencies=[Depends(require_worker)])
def report_render_prepared(render_id: str, payload: WorkerRenderPreparedRequest) -> dict[str, Any]:
    return prepare_render_output(render_id, payload)


@app.post("/api/renders/{render_id}/finalize", dependencies=[Depends(require_worker)])
def report_render_finalized(render_id: str, payload: WorkerRenderFinalizeRequest) -> dict[str, Any]:
    return finalize_render_output(render_id, payload)


@app.post("/api/renders/{render_id}/fail", dependencies=[Depends(require_worker)])
def report_render_failure(render_id: str, payload: WorkerRenderFailureRequest) -> dict[str, Any]:
    return fail_render_request(render_id, payload)


@app.post("/api/publishing/claim", dependencies=[Depends(require_worker)])
def claim_publishing(payload: WorkerPublishClaimRequest) -> dict[str, Any]:
    return {"publish": claim_next_youtube_publish(payload)}


@app.post("/api/publishing/{publish_id}/progress", dependencies=[Depends(require_worker)])
def report_publishing_progress(
    publish_id: str, payload: WorkerPublishProgressRequest
) -> dict[str, Any]:
    return update_youtube_publish_progress(publish_id, payload)


@app.post("/api/publishing/{publish_id}/session", dependencies=[Depends(require_worker)])
def report_publishing_session(
    publish_id: str, payload: WorkerPublishSessionRequest
) -> dict[str, Any]:
    return save_youtube_upload_session(publish_id, payload)


@app.post("/api/publishing/{publish_id}/uploaded", dependencies=[Depends(require_worker)])
def report_publishing_uploaded(
    publish_id: str, payload: WorkerPublishUploadedRequest
) -> dict[str, Any]:
    return mark_youtube_uploaded(publish_id, payload)


@app.post("/api/publishing/{publish_id}/status", dependencies=[Depends(require_worker)])
def report_publishing_status(
    publish_id: str, payload: WorkerPublishStatusRequest
) -> dict[str, Any]:
    return update_youtube_processing_status(publish_id, payload)


@app.post("/api/publishing/{publish_id}/fail", dependencies=[Depends(require_worker)])
def report_publishing_failure(
    publish_id: str, payload: WorkerPublishFailureRequest
) -> dict[str, Any]:
    return fail_youtube_publish(publish_id, payload)


@app.post("/api/music/catalog", dependencies=[Depends(require_worker)])
def update_music_catalog(payload: WorkerMusicCatalogUpdate) -> dict[str, Any]:
    now = utc_now()
    missing_previews: list[str] = []
    with connect_db() as db:
        db.execute("UPDATE music_tracks SET active=0 WHERE worker_id=?", (payload.worker_id,))
        for track in payload.tracks:
            relative_path = safe_relative_path(track.relative_path)
            expected_id = hashlib.sha256(relative_path.casefold().encode("utf-8")).hexdigest()[:32]
            if track.track_id != expected_id:
                raise HTTPException(status_code=422, detail="Music track identifier does not match its relative path")
            if not set(track.allowed_platforms).issubset({"tiktok", "youtube_shorts"}):
                raise HTTPException(status_code=422, detail="Music track contains an unsupported platform")
            eligible = music_track_eligible(track)
            metadata = {
                "title": track.title.strip(),
                "artist": track.artist.strip() or "Unknown artist",
                "genre": track.genre.strip(),
                "mood": track.mood,
                "bpm": track.bpm,
                "license_name": track.license_name.strip(),
                "rights_holder": track.rights_holder.strip(),
                "license_url": track.license_url.strip(),
                "attribution": track.attribution.strip(),
                "allowed_platforms": track.allowed_platforms,
                "commercial_use": track.commercial_use,
                "metadata_error": track.metadata_error,
                "preview_error": track.preview_error,
            }
            existing = db.execute(
                "SELECT preview_sha256, preview_ready FROM music_tracks WHERE track_id=?",
                (track.track_id,),
            ).fetchone()
            preview_path = PREVIEW_ROOT / "music" / f"{track.track_id}.mp3"
            preview_ready = bool(
                track.preview_sha256
                and existing
                and existing["preview_sha256"] == track.preview_sha256
                and existing["preview_ready"]
                and preview_path.is_file()
            )
            db.execute(
                """
                INSERT INTO music_tracks(
                    track_id, worker_id, relative_path, file_size, mtime_ns,
                    metadata_json, rights_verified, eligible, metadata_error,
                    preview_sha256, preview_ready, preview_error, active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(track_id) DO UPDATE SET
                    worker_id=excluded.worker_id,
                    relative_path=excluded.relative_path,
                    file_size=excluded.file_size,
                    mtime_ns=excluded.mtime_ns,
                    metadata_json=excluded.metadata_json,
                    rights_verified=excluded.rights_verified,
                    eligible=excluded.eligible,
                    metadata_error=excluded.metadata_error,
                    preview_sha256=excluded.preview_sha256,
                    preview_ready=excluded.preview_ready,
                    preview_error=excluded.preview_error,
                    active=1,
                    updated_at=excluded.updated_at
                """,
                (
                    track.track_id, payload.worker_id, relative_path, track.file_size,
                    track.mtime_ns, json.dumps(metadata), int(track.rights_verified),
                    int(eligible), track.metadata_error, track.preview_sha256,
                    int(preview_ready), track.preview_error, now,
                ),
            )
            if track.preview_sha256 and not preview_ready:
                missing_previews.append(track.track_id)
    return {"status": "synchronized", "track_count": len(payload.tracks), "preview_uploads_needed": missing_previews}


@app.post("/api/music/{track_id}/preview", dependencies=[Depends(require_worker)])
async def upload_music_preview(track_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{32}", track_id):
        raise HTTPException(status_code=404, detail="Music track not found")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "audio/mpeg":
        raise HTTPException(status_code=415, detail="Music previews must use audio/mpeg")
    body = await request.body()
    if not body or len(body) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Music preview must be between 1 byte and 8 MiB")
    digest = hashlib.sha256(body).hexdigest()
    supplied_digest = request.headers.get("x-preview-sha256", "").lower()
    if not supplied_digest or supplied_digest != digest:
        raise HTTPException(status_code=422, detail="Music preview checksum does not match")
    with connect_db() as db:
        row = db.execute(
            "SELECT preview_sha256, active FROM music_tracks WHERE track_id=?",
            (track_id,),
        ).fetchone()
        if not row or not row["active"]:
            raise HTTPException(status_code=404, detail="Music track not found")
        if row["preview_sha256"] != digest:
            raise HTTPException(status_code=409, detail="Music preview no longer matches the catalog")
        preview_dir = PREVIEW_ROOT / "music"
        preview_dir.mkdir(parents=True, exist_ok=True)
        destination = preview_dir / f"{track_id}.mp3"
        temporary = preview_dir / f".{track_id}.tmp"
        temporary.write_bytes(body)
        os.replace(temporary, destination)
        db.execute(
            "UPDATE music_tracks SET preview_ready=1, preview_error=NULL, updated_at=? WHERE track_id=?",
            (utc_now(), track_id),
        )
    return {"track_id": track_id, "preview_ready": True, "sha256": digest}


@app.put("/api/settings")
def update_settings(payload: SettingsUpdate) -> dict[str, Any]:
    values = payload.model_dump(exclude_unset=True)
    if "target_duration" in values and values["target_duration"] not in {"45", "60"}:
        raise HTTPException(status_code=422, detail="Target duration must be 45 or 60 seconds")
    if "render_quality" in values and values["render_quality"] not in {"720x1280", "1080x1920"}:
        raise HTTPException(status_code=422, detail="Unsupported render quality")
    if "output_profiles" in values:
        valid = {"tiktok", "youtube_shorts"}
        if not values["output_profiles"] or not set(values["output_profiles"]).issubset(valid):
            raise HTTPException(status_code=422, detail="Choose TikTok and/or YouTube Shorts")
    if values.get("youtube_auto_upload") is True:
        with connect_db() as db:
            connected = db.execute(
                "SELECT 1 FROM platform_accounts WHERE platform='youtube_shorts'"
            ).fetchone()
        if not connected:
            raise HTTPException(status_code=409, detail="Connect a YouTube channel before enabling automatic uploads")
    for key, label in (
        ("raw_folder", "Raw footage directory"),
        ("output_folder", "Finished exports directory"),
        ("music_library_folder", "Music library folder"),
    ):
        if key in values:
            folder = values[key].strip()
            if not folder:
                raise HTTPException(status_code=422, detail=f"{label} cannot be empty")
            values[key] = folder
    with connect_db() as db:
        for key, value in values.items():
            db.execute(
                "INSERT INTO settings(key, value_json) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (key, json.dumps(value)),
            )
        if values.get("production_mode") == "autonomous":
            db.execute(
                """
                UPDATE jobs SET autonomous_status='pending', autonomous_error=NULL, updated_at=?
                 WHERE status='analyzed' AND autonomous_status IN ('idle','manual')
                   AND creative_plan_json IS NULL
                """,
                (utc_now(),),
            )
        return read_settings(db)


@app.post("/api/workers/heartbeat", dependencies=[Depends(require_worker)])
def worker_heartbeat(payload: WorkerHeartbeat) -> dict[str, str]:
    now = utc_now()
    with connect_db() as db:
        db.execute(
            """
            INSERT INTO workers(id, name, hostname, status, capabilities_json, scan_count, last_seen)
            VALUES (?, ?, ?, 'online', ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              name=excluded.name,
              hostname=excluded.hostname,
              status='online',
              capabilities_json=excluded.capabilities_json,
              scan_count=excluded.scan_count,
              last_seen=excluded.last_seen
            """,
            (
                payload.worker_id,
                payload.name,
                payload.hostname,
                json.dumps(payload.capabilities),
                payload.scan_count,
                now,
            ),
        )
    return {"status": "accepted", "worker_id": payload.worker_id}


@app.post("/api/jobs/claim", dependencies=[Depends(require_worker)])
def claim_job(payload: JobClaimRequest) -> dict[str, Any]:
    job = claim_next_job(payload.worker_id)
    if job and job.get("status") == "analyzing":
        with connect_db() as db:
            settings = read_settings(db)
        job["stage3_vision_provider"] = settings.get("stage3_vision_provider", "local")
    return {"job": job}


@app.post("/api/deletions/claim", dependencies=[Depends(require_worker)])
def claim_deletion(payload: WorkerDeletionClaimRequest) -> dict[str, Any]:
    return {"deletion": claim_next_deletion(payload.worker_id)}


@app.post("/api/deletions/{deletion_id}/complete", dependencies=[Depends(require_worker)])
def complete_job_deletion(deletion_id: str, payload: WorkerDeletionUpdate) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", deletion_id):
        raise HTTPException(status_code=404, detail="Deletion request not found")
    preview_ids: list[str] = []
    now = utc_now()
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        request_row = db.execute(
            "SELECT * FROM job_deletion_requests WHERE id=?", (deletion_id,)
        ).fetchone()
        if (
            not request_row
            or request_row["status"] != "claimed"
            or request_row["claimed_by"] != payload.worker_id
            or not request_row["lease_expires_at"]
            or request_row["lease_expires_at"] <= now
        ):
            raise HTTPException(status_code=409, detail="Deletion request is no longer leased to this worker")

        job_id = request_row["job_id"]
        job = db.execute("SELECT id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job was already removed")

        preview_ids = [
            row["id"] for row in db.execute(
                "SELECT id FROM preview_requests WHERE job_id=?", (job_id,)
            ).fetchall()
        ]
        db.execute("DELETE FROM publish_requests WHERE job_id=?", (job_id,))
        db.execute("DELETE FROM render_requests WHERE job_id=?", (job_id,))
        db.execute("DELETE FROM preview_requests WHERE job_id=?", (job_id,))
        db.execute(
            "DELETE FROM notification_outbox WHERE event_id LIKE ?",
            (f"playframe:{job_id}:%",),
        )
        db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        db.execute("DELETE FROM job_deletion_requests WHERE id=?", (deletion_id,))

    _remove_source_preview_files(preview_ids)
    return {"status": "deleted", "job_id": job_id}


@app.post("/api/deletions/{deletion_id}/fail", dependencies=[Depends(require_worker)])
def fail_job_deletion(deletion_id: str, payload: WorkerDeletionUpdate) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", deletion_id):
        raise HTTPException(status_code=404, detail="Deletion request not found")
    now = utc_now()
    detail = (payload.error or "Worker cleanup failed")[:500]
    with connect_db() as db:
        request_row = db.execute(
            "SELECT * FROM job_deletion_requests WHERE id=?", (deletion_id,)
        ).fetchone()
        if (
            not request_row
            or request_row["status"] != "claimed"
            or request_row["claimed_by"] != payload.worker_id
        ):
            raise HTTPException(status_code=409, detail="Deletion request is no longer leased to this worker")
        db.execute(
            """
            UPDATE job_deletion_requests
               SET status='failed', claimed_by=NULL, lease_expires_at=NULL,
                   error=?, updated_at=?
             WHERE id=?
            """,
            (detail, now, deletion_id),
        )
        db.execute(
            """
            UPDATE jobs SET status='failed', progress=0,
                message=?, updated_at=? WHERE id=?
            """,
            (f"Cleanup failed: {detail}"[:500], now, request_row["job_id"]),
        )
    return {"status": "failed", "job_id": request_row["job_id"], "error": detail}


@app.post("/api/worker/vision", dependencies=[Depends(require_worker)])
def worker_stage3_vision(payload: WorkerVisionRequest) -> dict[str, Any]:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="OpenRouter API key is not configured for Stage 3 vision")

    with connect_db() as db:
        job = db.execute(
            "SELECT status, claimed_by, lease_expires_at FROM jobs WHERE id=?",
            (payload.job_id,),
        ).fetchone()
    now = utc_now()
    if (
        not job
        or job["status"] != "analyzing"
        or job["claimed_by"] != payload.worker_id
        or not job["lease_expires_at"]
        or job["lease_expires_at"] <= now
    ):
        raise HTTPException(status_code=409, detail="Worker does not hold an active analysis lease for this job")

    maximum_images = 5 if payload.operation == "game_detection" else 12
    if len(payload.images) > maximum_images:
        raise HTTPException(
            status_code=413,
            detail=f"{payload.operation} accepts at most {maximum_images} sampled frames",
        )

    total_bytes = 0
    for image in payload.images:
        if len(image) > 2_000_000:
            raise HTTPException(status_code=413, detail="A sampled vision frame exceeds the per-image size limit")
        try:
            raw = base64.b64decode(image, validate=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="A sampled vision frame is not valid base64") from exc
        if raw[:2] != bytes((255, 216)):
            raise HTTPException(status_code=422, detail="Stage 3 vision accepts JPEG frames only")
        total_bytes += len(raw)
    if total_bytes > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="The sampled frame batch exceeds the 8 MiB limit")

    cache_digest = hashlib.sha256()
    for value in (payload.operation, OPENROUTER_VISION_MODEL, payload.prompt, *payload.images):
        cache_digest.update(value.encode("utf-8"))
        cache_digest.update(b"\0")
    cache_key = cache_digest.hexdigest()
    cache_expiry = (
        datetime.now(timezone.utc) - timedelta(days=STAGE3_VISION_CACHE_TTL_DAYS)
    ).isoformat()
    with connect_db() as db:
        cached = db.execute(
            """
            SELECT result_json, model, usage_json
              FROM stage3_vision_cache
             WHERE cache_key=? AND created_at>=?
            """,
            (cache_key, cache_expiry),
        ).fetchone()
    if cached:
        try:
            cached_result = json.loads(cached["result_json"])
            cached_original_usage = json.loads(cached["usage_json"])
        except (TypeError, json.JSONDecodeError):
            cached_result = None
            cached_original_usage = {}
        if isinstance(cached_result, dict):
            LOG.info(
                "Stage 3 vision cache hit for job %s operation=%s model=%s",
                payload.job_id,
                payload.operation,
                cached["model"],
            )
            return {
                "result": cached_result,
                "model": cached["model"],
                "usage": {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                },
                "cached": True,
                "cached_original_usage": cached_original_usage,
            }

    try:
        result = evaluate_openrouter_vision(
            api_key=api_key,
            model=OPENROUTER_VISION_MODEL,
            prompt=payload.prompt,
            images=payload.images,
        )
    except OpenRouterVisionError as exc:
        LOG.warning(
            "OpenRouter Stage 3 vision failed for job %s (%s): %s",
            payload.job_id,
            payload.operation,
            str(exc)[:300],
        )
        raise HTTPException(status_code=502, detail=f"OpenRouter Stage 3 vision failed: {exc}") from exc

    usage = result.get("usage") or {}
    try:
        serialized_result = json.dumps(result.get("result"), ensure_ascii=False, separators=(",", ":"))
        serialized_usage = json.dumps(usage, ensure_ascii=False, separators=(",", ":"))
        with connect_db() as db:
            db.execute(
                """
                INSERT OR REPLACE INTO stage3_vision_cache(
                    cache_key, result_json, model, usage_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    serialized_result,
                    str(result.get("model") or OPENROUTER_VISION_MODEL)[:160],
                    serialized_usage,
                    utc_now(),
                ),
            )
            db.execute(
                "DELETE FROM stage3_vision_cache WHERE created_at < ?",
                (cache_expiry,),
            )
            db.execute(
                """
                DELETE FROM stage3_vision_cache
                 WHERE cache_key IN (
                     SELECT cache_key FROM stage3_vision_cache
                      ORDER BY created_at DESC
                      LIMIT -1 OFFSET ?
                 )
                """,
                (STAGE3_VISION_CACHE_MAX_ENTRIES,),
            )
    except (TypeError, ValueError, sqlite3.Error):
        LOG.warning("Could not persist Stage 3 vision cache entry for job %s", payload.job_id)

    LOG.info(
        "OpenRouter Stage 3 vision completed for job %s operation=%s images=%s model=%s input_tokens=%s output_tokens=%s cache_hit=false",
        payload.job_id,
        payload.operation,
        len(payload.images),
        result.get("model", OPENROUTER_VISION_MODEL),
        usage.get("prompt_tokens", "unknown"),
        usage.get("completion_tokens", "unknown"),
    )
    return {**result, "cached": False}


@app.post("/api/jobs/{job_id}/progress", dependencies=[Depends(require_worker)])
def report_job_progress(job_id: str, payload: JobProgressUpdate) -> dict[str, Any]:
    return {"job": update_job_progress(job_id, payload)}


@app.post("/api/jobs", dependencies=[Depends(require_worker)])
def register_job(payload: JobRegistration) -> dict[str, Any]:
    relative_path = safe_relative_path(payload.source_path)
    fingerprint_input = f"{relative_path}\0{payload.size_bytes}\0{payload.modified_ns}"
    fingerprint = hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest()
    now = utc_now()
    with connect_db() as db:
        selected_game_profile = payload.game_profile.strip().lower()
        if selected_game_profile == "auto":
            configured_profile = read_settings(db).get("default_game_profile", "auto")
            if configured_profile != "auto":
                selected_game_profile = configured_profile
        existing = db.execute(
            "SELECT * FROM jobs WHERE source_fingerprint = ?", (fingerprint,)
        ).fetchone()
        if existing:
            return {"created": False, "job": serialize_job(existing)}
        job_id = fingerprint[:24]
        db.execute(
            """
            INSERT INTO jobs(
              id, source_path, source_size, source_mtime_ns, source_fingerprint,
              game_profile, status, progress, message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'queued', 0,
                      'Discovered; waiting for worker execution milestone', ?, ?)
            """,
            (
                job_id,
                relative_path,
                payload.size_bytes,
                payload.modified_ns,
                fingerprint,
                selected_game_profile,
                now,
                now,
            ),
        )
        row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return {"created": True, "job": serialize_job(row)}
