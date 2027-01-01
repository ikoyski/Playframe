# Worker protocol and job lifecycle

The Playframe Worker initiates all network calls to Studio. Studio never SSHes into the worker. Worker API routes use a bearer token separate from browser-session authentication.

## Authentication and leases

Worker API calls carry:

~~~http
Authorization: Bearer <PLAYFRAME_WORKER_TOKEN>
~~~

The same token is configured privately in the server and worker environment files. The worker sends a heartbeat and capability report during its loop. A worker must have a recent heartbeat before it can claim work.

Job claims use expiring leases. The default job lease is 900 seconds; the default render lease is 1800 seconds. Progress updates renew the active lease. If a staging lease expires, the job can return to intake for a clean copy. If an analysis lease expires, the job returns to staged and must be retried by the same worker that owns its local SSD copy.

## Main processing lifecycle

~~~text
raw file
  -> stable-file scan
  -> registration / queued
  -> staging
  -> staged (size + SHA-256 verified)
  -> analyzing
  -> analyzed (candidate and POV report)
  -> assisted draft + cut previews + human approval
     or autonomous plan + machine validation/approval
  -> render queue (only when server render gate is enabled)
  -> rendering / publishing-to-output
  -> completed (verified master export)
  -> optional YouTube publishing lifecycle
~~~

A job state of `analyzed` is not a completed export. A render completion and a platform upload completion are separate results.

## Intake and staging

The worker:
- Recursively scans the raw mount for supported media files.
- Requires file size and modification time to remain unchanged for the configured stability period (default 45 seconds).
- Uses FFprobe to reject unreadable sources and extracts duration/format metadata.
- Registers only a path relative to the configured raw root. Registration is idempotent for an unchanged path/size/mtime fingerprint.
- Rejects absolute paths, parent traversal and symlinks that resolve outside the raw root.
- Checks source identity before and after staging, then compares source and staged byte count and SHA-256.
- Reports `staged` only after verification.

The raw folder's normal intake mount is read-only. The source is not modified as part of normal processing.

## Analysis and Stage 3

The worker reads only its verified staged copy. It submits progress updates and a structured analysis report to Studio.

The analysis report includes:
- Media metadata and sampling configuration.
- Game profile request, resolution and detection evidence.
- Tesseract OCR-derived game events.
- Scene-change timestamps and audio-activity peaks.
- Candidate IDs, title, time window, confidence and evidence anchors.
- Separate GLM-OCR and POV assessment objects.
- POV verdict, score components, visible evidence and kill/assist attribution.

Local Stage 3 uses Ollama on the worker host. Cloud Stage 3 uses the server's worker-authenticated `POST /api/worker/vision` proxy. GLM-OCR always runs locally and precedes the POV task. The provider selection and detailed request limits are documented in [Stage 3 providers](stage3-vision-providers.md).

## Autonomous planning

After analysis, the worker posts to:

~~~http
POST /api/autonomous/advance
~~~

Studio does nothing if the database production mode is not Autonomous. In Autonomous mode, Studio uses OpenRouter Stage 5 to build a plan, then independently checks POV qualification, plan schema, source windows, clip lengths, total runtime and music eligibility. A machine-approval decision is stored separately from human review.

If the server render gate is disabled, the plan remains machine-approved and waits. If enabled, Studio can enqueue a render. A failed autonomous attempt is recorded on the job and surfaced in the dashboard; it does not delete the source.

## Assisted planning and source-cut previews

In Assisted mode, the operator requests a Creative Director draft from Studio. Studio sends compact evidence to OpenRouter and persists the validated plan. The operator may request source-cut previews; the worker claims them through its authenticated outbound connection and creates low-resolution MP4 proxies from its verified local scratch copy.

Relevant routes:
- `POST /api/previews/claim`
- `POST /api/previews/{preview_id}/complete`
- `POST /api/previews/{preview_id}/fail`

Preview completion uploads an MP4 proxy (maximum 16 MiB) through a worker-authenticated endpoint. Studio serves it to authenticated browser sessions. The user must acknowledge every proposed clip before human approval. Approval does not automatically queue a render; the operator must request the render separately, and the server render gate must be enabled.

## Rendering and export verification

The worker claims renders through `POST /api/renders/claim`. It claims only when the output directory is a mounted, writable `/media/output` volume. Before encoding it revalidates the job-scoped staged path, file size and source SHA-256.

The renderer produces one 9:16 H.264 master MP4. It uses approved effects and transitions, opening/closing overlays, captions and normalized original game audio. Eligible local music may be mixed when included in the plan.

The worker writes the export into a render-specific staging folder under shared output, validates media properties, computes SHA-256 and reports the prepared manifest. Studio checks the current approval and plan version before finalization. The worker promotes the file into its final job/render-specific directory; only then does Studio mark the render completed.

Render endpoints:
- `POST /api/renders/claim`
- `POST /api/renders/{render_id}/progress`
- `POST /api/renders/{render_id}/prepared`
- `POST /api/renders/{render_id}/finalize`
- `POST /api/renders/{render_id}/fail`

A failed upload to a publishing platform does not change a completed render's verified status.

## Music catalog

The worker sends a music catalog snapshot through `POST /api/music/catalog` and uploads short MP3 previews through `POST /api/music/{track_id}/preview`. The source audio and sidecars remain on shared storage. See [Music library](music-library.md).

## YouTube publishing

For YouTube Shorts, the worker claims upload tasks through `POST /api/publishing/claim`. It uploads the verified master from the shared output mount, stores resumable upload session updates, reports transfer progress and polls YouTube processing status.

Publishing endpoints include:
- `POST /api/publishing/claim`
- `POST /api/publishing/{publish_id}/progress`
- `POST /api/publishing/{publish_id}/session`
- `POST /api/publishing/{publish_id}/uploaded`
- `POST /api/publishing/{publish_id}/status`
- `POST /api/publishing/{publish_id}/fail`

Studio retains the OAuth refresh token and gives the worker a short-lived access token for the claimed task. The worker verifies the local output file against the render manifest before transfer.

## Explicit failed-job deletion

Studio's Delete action for an eligible failed job queues a worker-owned cleanup request. The worker uses the separate `/media/raw-delete` writable mount, verifies that the raw file still matches the registered size and modification time, then removes only that one source file and the temporary files owned by that job. It does not clear the raw folder. If file identity has changed or the source path is unsafe, deletion is refused and reported.

Treat this action as destructive: it can delete the original raw recording. Normal scan, staging, analysis and rendering do not delete source footage.

## Core routes at a glance

| Route | Purpose |
|---|---|
| `GET /api/health` | Public liveness check |
| `POST /api/workers/heartbeat` | Worker presence and capabilities |
| `POST /api/jobs` | Idempotent stable-source registration |
| `POST /api/jobs/claim` | Claim staging or same-worker analysis work |
| `POST /api/deletions/claim` | Claim an explicit failed-job cleanup request |
| `POST /api/deletions/{deletion_id}/complete` / `fail` | Report verified cleanup completion or refusal/failure |
| `POST /api/jobs/{job_id}/progress` | Stage, report analysis and renew lease |
| `POST /api/worker/vision` | Cloud Stage 3 proxy; worker-authenticated |
| `POST /api/autonomous/advance` | Ask Studio to advance Autonomous planning |
| `POST /api/previews/claim` | Claim a source-cut preview |
| `POST /api/renders/claim` | Claim an approved render |
| `POST /api/publishing/claim` | Claim a YouTube upload or processing poll |
