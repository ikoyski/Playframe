from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from .auth import AppAuthGate, SESSION_COOKIE_NAME, get_client_key, is_same_origin
from .creative_director import CreativeDirectorError, generate_edit_plan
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
JOB_LEASE_SECONDS = max(60, min(int(os.getenv("SAVAGE_JOB_LEASE_SECONDS", "900")), 3600))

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
    ("POST", "/api/jobs/claim"),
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
    if (method, path) in WORKER_ONLY_ENDPOINTS or is_worker_progress:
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
                updated_at TEXT NOT NULL,
                claimed_by TEXT,
                lease_expires_at TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                staged_path TEXT,
                source_sha256 TEXT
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
        }
        for column, definition in migrations.items():
            if column not in job_columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {column} {definition}")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_lease "
            "ON jobs(status, lease_expires_at, created_at)"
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


class JobClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)


class JobProgressUpdate(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    status: Literal["staging", "staged", "analyzing", "analyzed", "failed"]
    progress: float = Field(ge=0, le=100)
    message: str = Field(min_length=1, max_length=500)
    staged_path: str | None = Field(default=None, max_length=1024)
    source_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    analysis_report: dict[str, Any] | None = None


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
        db.execute(
            """
            UPDATE jobs
               SET creative_plan_json=?, creative_plan_updated_at=?, updated_at=?
             WHERE id=? AND status='analyzed'
            """,
            (
                json.dumps(creative_plan, ensure_ascii=False, separators=(",", ":")),
                now,
                now,
                job_id,
            ),
        )
        updated = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return {"job": serialize_job(updated)}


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


@app.post("/api/jobs/claim", dependencies=[Depends(require_worker)])
def claim_job(payload: JobClaimRequest) -> dict[str, Any]:
    return {"job": claim_next_job(payload.worker_id)}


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
