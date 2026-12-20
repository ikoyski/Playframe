# Worker protocol (initial)

The worker initiates all connections to the control plane. The control plane does not SSH into the laptop and does not need inbound access to it.

## Authentication

Worker requests send:

```http
Authorization: Bearer <SAVAGE_WORKER_TOKEN>
```

Use a long random token shared through deployment environment variables. Do not put it in source control or dashboard responses.

## Initial endpoints

- `POST /api/workers/heartbeat` — register/update a worker and report capabilities and scan count.
- `POST /api/jobs` — register a stable, readable source file. Idempotent by source fingerprint.
- `GET /api/health` — unauthenticated liveness check for monitoring.
- `GET /api/dashboard` and `GET /api/jobs` — dashboard read models.

The job-claim and progress endpoints will be introduced with the execution milestone. Until then, registered jobs remain queued.

## Job identity

The control plane computes a SHA-256 fingerprint from the normalized relative source path, file size and modification timestamp (nanoseconds). A repeated scan of the same unchanged file returns the existing job instead of adding another row.

The worker submits only a path relative to its configured raw directory. Absolute paths and parent traversal are rejected.

## Capability report

The worker should report:
- OS and architecture
- Worker agent version
- FFmpeg and FFprobe versions
- NVENC availability
- GPU name when discoverable
- Scratch root and free bytes
- Last successful scan time and number of candidate files

Never report API tokens, local usernames, or unrelated host inventory.
