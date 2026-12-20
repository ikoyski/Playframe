from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from .auth import AppAuthGate, SESSION_COOKIE_NAME, get_client_key, is_same_origin
from pydantic import BaseModel, Field

APP_ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("SAVAGE_DATABASE_PATH", "/data/savageeditor.db"))
WORKER_TOKEN = os.getenv("SAVAGE_WORKER_TOKEN", "")
RAW_FOLDER = os.getenv(
    "SAVAGE_RAW_FOLDER",
    r"\\shared-pve.local\shared\gameplay-channel\raw",
)
OUTPUT_FOLDER = os.getenv(
    "SAVAGE_OUTPUT_FOLDER",
    r"\\shared-pve.local\shared\gameplay-channel\output",
)
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/auto")

DEFAULT_SETTINGS: dict[str, Any] = {
    "raw_folder": RAW_FOLDER,
    "output_folder": OUTPUT_FOLDER,
    "target_duration": "auto",
    "render_quality": "1080x1920",
    "max_parallel_jobs": 1,
    "output_profiles": ["tiktok", "youtube_shorts"],
}

app = FastAPI(
    title="SavageEditor",
    version="0.1.0",
    docs_url=None,
    redoc_url=None,
)

auth_gate = AppAuthGate()
WORKER_ONLY_ENDPOINTS = {
    ("POST", "/api/workers/heartbeat"),
    ("POST", "/api/jobs"),
}


@app.middleware("http")
async def application_auth_middleware(request: Request, call_next):
    method = request.method.upper()
    path = request.url.path

    # Machine endpoints keep their independent Bearer-token authentication.
    if (method, path) in WORKER_ONLY_ENDPOINTS:
        return await call_next(request)
    if (method, path) == ("GET", "/api/health"):
        return await call_next(request)
    if (method, path) == ("GET", "/login"):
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
                updated_at TEXT NOT NULL
            );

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

            CREATE INDEX IF NOT EXISTS idx_jobs_status_created
                ON jobs(status, created_at DESC);
            """
        )
        for key, value in DEFAULT_SETTINGS.items():
            db.execute(
                "INSERT OR IGNORE INTO settings(key, value_json) VALUES (?, ?)",
                (key, json.dumps(value)),
            )


@app.on_event("startup")
def on_startup() -> None:
    initialize_database()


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


class SettingsUpdate(BaseModel):
    raw_folder: str | None = None
    output_folder: str | None = None
    target_duration: str | None = None
    render_quality: str | None = None
    max_parallel_jobs: int | None = Field(default=None, ge=1, le=1)
    output_profiles: list[str] | None = None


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


def serialize_job(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def read_settings(db: sqlite3.Connection) -> dict[str, Any]:
    rows = db.execute("SELECT key, value_json FROM settings").fetchall()
    result = {row["key"]: json.loads(row["value_json"]) for row in rows}
    result["openrouter_configured"] = bool(os.getenv("OPENROUTER_API_KEY"))
    result["openrouter_model"] = OPENROUTER_MODEL
    result["jarvis_webhook_configured"] = bool(os.getenv("JARVIS_WEBHOOK_URL"))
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
    return {"status": "ok", "service": "savage-editor"}


@app.get("/api/dashboard")
def dashboard_data() -> dict[str, Any]:
    with connect_db() as db:
        stale_before = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        db.execute("UPDATE workers SET status = 'offline' WHERE last_seen < ?", (stale_before,))
        counts = {
            row["status"]: row["count"]
            for row in db.execute("SELECT status, COUNT(*) AS count FROM jobs GROUP BY status")
        }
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
            for row in db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 12")
        ]
        return {
            "counts": counts,
            "workers": workers,
            "recent_jobs": recent_jobs,
            "settings": read_settings(db),
        }


@app.get("/api/jobs")
def list_jobs(limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(limit, 200))
    with connect_db() as db:
        rows = db.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return {"jobs": [serialize_job(row) for row in rows]}


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    with connect_db() as db:
        return read_settings(db)


@app.put("/api/settings")
def update_settings(payload: SettingsUpdate) -> dict[str, Any]:
    values = payload.model_dump(exclude_unset=True)
    if "target_duration" in values and values["target_duration"] != "auto":
        raise HTTPException(status_code=422, detail="The initial release supports AI-selected duration only")
    if "render_quality" in values and values["render_quality"] not in {"720x1280", "1080x1920"}:
        raise HTTPException(status_code=422, detail="Unsupported render quality")
    if "output_profiles" in values:
        valid = {"tiktok", "youtube_shorts"}
        if not values["output_profiles"] or not set(values["output_profiles"]).issubset(valid):
            raise HTTPException(status_code=422, detail="Choose TikTok and/or YouTube Shorts")
    with connect_db() as db:
        for key, value in values.items():
            db.execute(
                "INSERT INTO settings(key, value_json) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (key, json.dumps(value)),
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


@app.post("/api/jobs", dependencies=[Depends(require_worker)])
def register_job(payload: JobRegistration) -> dict[str, Any]:
    relative_path = safe_relative_path(payload.source_path)
    fingerprint_input = f"{relative_path}\0{payload.size_bytes}\0{payload.modified_ns}"
    fingerprint = hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest()
    now = utc_now()
    with connect_db() as db:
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
                payload.game_profile,
                now,
                now,
            ),
        )
        row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return {"created": True, "job": serialize_job(row)}
