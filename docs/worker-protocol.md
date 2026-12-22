# Playframe worker protocol

The worker initiates all connections to the control plane. The control plane never SSHes into the laptop and requires no inbound laptop port.

## Authentication

All worker endpoints require:

```http
Authorization: Bearer <PLAYFRAME_WORKER_TOKEN>
```

The token is shared through private deployment environment files. Never place it in source control, job data, logs, or dashboard responses.

## Endpoints

- `POST /api/workers/heartbeat` — register/update a worker and report capabilities and current unique candidate-file count.
- `POST /api/jobs` — register a stable, readable source file. Registration is idempotent by source fingerprint.
- `POST /api/jobs/claim` — claim the oldest queued job. The worker must have sent a recent heartbeat.
- `POST /api/jobs/{job_id}/progress` — renew a staging or analysis lease and report progress, verified staging, completed analysis, or a failure.
- `GET /api/health` — unauthenticated liveness check for monitoring.
- `GET /api/dashboard` and `GET /api/jobs` — browser-session-protected dashboard read models.

## Job lifecycle

```text
queued -> staging -> staged -> analyzing -> analyzed
                  \-> failed             \-> failed
```

A claim moves one queued job to `staging`, assigns it to the worker, increments `attempt_count`, and creates a 15-minute lease by default. The lease duration can be configured on the server with `PLAYFRAME_JOB_LEASE_SECONDS` (60–3600 seconds).

Progress updates extend the lease and refresh the worker heartbeat. If a worker disappears before staging completes, the next claim request returns expired staging jobs to `queued`; the next attempt starts with a clean temporary copy.

A successful staging report requires:
- `progress: 100`
- a path relative to the worker scratch directory
- a 64-character SHA-256 checksum

The same worker then claims its own staged job for analysis. The server assigns a separate expiring analysis lease and increments `analysis_attempt_count`. Analysis progress renews the lease. An expired analysis lease returns the job to `staged` for retry by the worker that owns the local scratch copy; a different worker cannot claim a job whose staged file exists only on another machine.

An `analyzed` report requires `progress: 100`, schema version 1, and a candidate list. The control plane stores the JSON report in SQLite with a 512 KiB limit. The report includes media metadata, sparse sampling settings, the requested/resolved game profile and detection method, profile-specific OCR events, scene-change timestamps, audio-activity peaks, and timestamped candidate windows. Automatic profile detection uses distinctive OCR signatures for MLBB, CODM and Left 4 Dead 2; ambiguous evidence falls back to generic. World War Z currently uses generic scene/audio signals only. **Analyzed is not completed.** No AI edit approval, render, output upload, or completion notification occurs in this milestone. Explicit analysis errors become `failed` for operator inspection; abandoned analysis leases return to `staged`.

## Job identity and source safety

The control plane computes a SHA-256 fingerprint from the normalized relative source path, file size, and modification timestamp (nanoseconds). Repeated scans of the same unchanged file return the existing job.

The worker submits only a path relative to its configured raw directory. Both the server and worker reject absolute paths and parent traversal. The worker also resolves the path and refuses symlinks that escape the raw root.

The worker verifies the source size and modification time against the registered job before and after copying. It hashes the bytes read from the raw source, independently hashes the local scratch copy, and only reports `staged` when the sizes and digests match. Raw footage is mounted/read as read-only and is never modified or deleted.

## Worker identity and capabilities

Set a unique, stable `PLAYFRAME_WORKER_NAME` per machine. Unless `PLAYFRAME_WORKER_ID` is explicitly supplied, the worker ID is derived from that name, so Docker container recreation does not create a new worker identity.

The worker reports:
- OS and architecture
- Worker agent version
- FFmpeg and FFprobe versions
- NVENC availability
- Tesseract OCR availability and version
- Scratch root and free bytes
- Current number of unique candidate video files

Never report API tokens, local usernames, or unrelated host inventory.
