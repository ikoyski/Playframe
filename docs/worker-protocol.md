# SavageEditor worker protocol

The worker initiates all connections to the control plane. The control plane never SSHes into the laptop and requires no inbound laptop port.

## Authentication

All worker endpoints require:

```http
Authorization: Bearer <SAVAGE_WORKER_TOKEN>
```

The token is shared through private deployment environment files. Never place it in source control, job data, logs, or dashboard responses.

## Endpoints

- `POST /api/workers/heartbeat` — register/update a worker and report capabilities and current unique candidate-file count.
- `POST /api/jobs` — register a stable, readable source file. Registration is idempotent by source fingerprint.
- `POST /api/jobs/claim` — claim the oldest queued job. The worker must have sent a recent heartbeat.
- `POST /api/jobs/{job_id}/progress` — renew a staging lease and report staging progress, verified staging, or a staging failure.
- `GET /api/health` — unauthenticated liveness check for monitoring.
- `GET /api/dashboard` and `GET /api/jobs` — browser-session-protected dashboard read models.

## Job lifecycle in this milestone

```text
queued -> staging -> staged
                  \-> failed
```

A claim moves one queued job to `staging`, assigns it to the worker, increments `attempt_count`, and creates a 15-minute lease by default. The lease duration can be configured on the server with `SAVAGE_JOB_LEASE_SECONDS` (60–3600 seconds).

Progress updates extend the lease and refresh the worker heartbeat. If a worker disappears before staging completes, the next claim request returns expired staging jobs to `queued`; the next attempt starts with a clean temporary copy.

A successful staging report requires:
- `progress: 100`
- a path relative to the worker scratch directory
- a 64-character SHA-256 checksum

The server then marks the job `staged`, clears the lease, and retains the worker assignment for inspection. **Staged is not completed.** No render, output upload, or completion notification occurs in this milestone. Explicit staging errors become `failed` for operator inspection; abandoned leases are automatically retryable.

## Job identity and source safety

The control plane computes a SHA-256 fingerprint from the normalized relative source path, file size, and modification timestamp (nanoseconds). Repeated scans of the same unchanged file return the existing job.

The worker submits only a path relative to its configured raw directory. Both the server and worker reject absolute paths and parent traversal. The worker also resolves the path and refuses symlinks that escape the raw root.

The worker verifies the source size and modification time against the registered job before and after copying. It hashes the bytes read from the raw source, independently hashes the local scratch copy, and only reports `staged` when the sizes and digests match. Raw footage is mounted/read as read-only and is never modified or deleted.

## Worker identity and capabilities

Set a unique, stable `SAVAGE_WORKER_NAME` per machine. Unless `SAVAGE_WORKER_ID` is explicitly supplied, the worker ID is derived from that name, so Docker container recreation does not create a new worker identity.

The worker reports:
- OS and architecture
- Worker agent version
- FFmpeg and FFprobe versions
- NVENC availability
- Scratch root and free bytes
- Current number of unique candidate video files

Never report API tokens, local usernames, or unrelated host inventory.
