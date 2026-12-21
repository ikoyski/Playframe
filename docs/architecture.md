# SavageEditor architecture

## Goals

SavageEditor is an autonomous gameplay-to-short-video production system. The user drops original recordings into a shared folder; the system discovers stable files, creates jobs, analyses gameplay, chooses highlights and an editing treatment, renders vertical exports on a dedicated worker, and stores the deliverables back on shared storage.

The system is independent of Jarvis-Command. Jarvis is an optional notification receiver only.

## Physical layout

- **Control plane — util-pve:** FastAPI, dashboard, SQLite, settings, job queue, worker registry and webhook outbox.
- **Media repository — shared-pve:** SMB share at `\\shared-pve.local\shared\gameplay-channel`.
- **Rendering worker — Ryzen laptop:** Watches the mounted SMB raw folder, uses its own SSD for scratch/intermediate media, and performs CPU/GPU media processing.
- **AI provider — OpenRouter (optional):** Supplies a structured creative plan from compact candidate IDs, timestamps, confidence and evidence labels. Source media, frames and audio remain on the laptop and are not uploaded in the creative-plan workflow.
- **Notification receiver — Jarvis (optional):** Receives an outbound event after outputs have been validated.

## Media paths

The initial folder contract is:

```text
gameplay-channel/
  raw/          # Original recordings; SavageEditor never modifies or deletes these
  processing/   # Optional shared job manifests / operator visibility
  output/       # Final TikTok and YouTube Shorts exports
  thumbnails/   # Final preview images
  failed/       # Optional copies of failed deliverables; originals remain in raw
  archive/      # Optional user-managed archive
```

The laptop mounts the share and exposes the raw and output locations to its worker. It copies each source to a local SSD scratch directory before frame extraction or rendering. Scratch files are disposable and are only removed after successful output upload and verification.

## Processing lifecycle

1. Worker scans raw recursively and ignores partial/unsupported files.
2. File must keep the same size and modification time for the configured stability window.
3. Worker verifies media readability using FFprobe.
4. Worker registers a job with the control plane. Source path is relative to the configured raw root; no arbitrary host path is accepted by the API.
5. The control plane deduplicates by source path, size and modification timestamp.
6. A recently heartbeating worker claims the oldest queued job. The control plane assigns an expiring lease and increments the attempt count.
7. Worker checks local scratch capacity, verifies the raw source still matches the registered size and modification timestamp, then copies it to a job-specific scratch directory.
8. Worker hashes the source stream and independently hashes the staged copy. It reports `staged` only after byte count and SHA-256 match. Progress updates renew the lease; expired leases return abandoned staging jobs to the queue.
9. Analysis extracts sparse frames, FFmpeg scene-change timestamps, audio activity peaks and MLBB UI evidence with Tesseract OCR. Heuristic candidates combine timestamped signals and are stored as structured JSON in SQLite.
10. When an operator explicitly requests a plan from the dashboard, the control plane sends compact candidate metadata to OpenRouter. The request excludes video, sampled frames, images and audio. OpenRouter returns a strict JSON edit-plan draft; the control plane validates candidate IDs and every source cut range against the original analysis before saving the plan and provider usage metadata in SQLite.
11. The operator chooses a 45- or 60-second target. The Creative Director proposes a sequence with 4–18-second cuts, validates every cut against its source candidate window, and constrains total planned runtime to 80–100% of the selected target.
12. For each proposed cut, the control plane queues a preview request. The laptop worker claims it using its existing authenticated outbound connection, reads only the verified local SSD staging copy, and uses FFmpeg to create a low-resolution review proxy with its longest edge capped at 640 pixels, preserving source orientation. The proxy is uploaded to the control plane (16 MiB maximum); the raw source and full staged recording are never exposed through a browser endpoint.
13. The dashboard serves each proxy through the authenticated application session. The operator must review every cut and acknowledge each one. Approval is rejected by the API until all proposed cuts have a ready preview and every candidate ID is explicitly acknowledged. A rejected plan must be regenerated before it can be approved.
14. Review state is persisted separately from the AI plan. Regenerating a plan resets approval and marks older preview requests stale, preventing approval against previews from a different edit.
15. Approval is a human review record only. It does not create a render job, enable rendering, or publish anything. The future deterministic FFmpeg pipeline will execute only a current approved plan and create platform-specific exports.
16. The worker will upload final exports to output, verify size/checksum, then report completion.
17. The control plane will emit a durable notification event; Jarvis delivery is optional and retryable.

The current implementation covers steps 1–14. A `staged` job means only that a verified source copy exists on local scratch. An `analyzed` job has a heuristic candidate report. A creative plan remains a proposal until its preview clips are reviewed and the operator approves it. Even an approved plan is not a rendered output; rendering and publishing remain disabled.

## Game profiles

Game profiles are pluggable evidence providers, not separate pipelines.

Initial profile priorities:
- Mobile Legends: Bang Bang — kill announcements (including Maniac/Savage), team fights, objectives, clutch escapes, match result.
- Call of Duty: Mobile — kill feed, multi-kills, streaks, objective events, clutch plays, match result.
- World War Z — horde density, special infected, swarm encounters, escapes, survival events.
- Left 4 Dead 2 — horde and special infected encounters, rescues, incapacitations, escapes and funny failures.
- Generic — scene changes, motion/action intensity, audio peaks, OCR changes and optional commentary transcript.

Detectors produce timestamped evidence and confidence. The AI chooses moments; profile code must not silently declare a highlight based only on one noisy signal.

## Resource policy

- One active render per laptop by default.
- No local LLM is required. Do not start, stop, unload or reconfigure the user's existing Ollama service.
- OpenRouter creative-plan requests contain candidate metadata and short OCR labels only, not entire raw recordings, frames, images or audio. The control plane validates every proposed clip against the saved candidate window and target runtime before persistence.
- Source-cut previews are rendered on the laptop from its local staged copy, then uploaded as low-resolution proxies. Preview files are served only through the authenticated dashboard; raw footage is never proxied or exposed by the control plane.
- Preview uploads require the worker bearer token, a live worker lease, the current plan version and an MP4 payload no larger than 16 MiB.
- Check scratch free space before copying.
- Prefer NVENC when the installed FFmpeg build and NVIDIA driver expose it; fall back to CPU encoding.
- Worker reports capabilities (OS, FFmpeg, FFprobe, NVENC availability, free scratch space) to the control plane.
- If the worker is offline, raw footage remains untouched and queued work waits.

## Security and reliability

- Worker-to-control-plane calls use a bearer token; never log or return it.
- Bind the control-plane container to loopback on util-pve and publish it through the existing HTTPS reverse proxy. The browser dashboard uses a shared-password session gate; see [Dashboard security](security.md).
- Keep OpenRouter and Jarvis secrets in environment variables or a secret manager, never in SQLite or browser-visible settings.
- Worker registration and job submission are idempotent.
- Job claims are serialized in SQLite; each active staging job is owned by one worker and protected by an expiring lease.
- Progress updates renew leases and refresh worker presence. Expired staging leases return to the intake queue; expired analysis leases return to staged on the same worker, because scratch files are machine-local.
- Worker source paths are resolved beneath the configured raw root; symlinks escaping that root are rejected.
- Browser preview and approval APIs use the dashboard's authenticated session; worker preview claim/upload APIs require the independent worker bearer token.
- Preview workers validate job-scoped scratch paths, cut duration and source file size before invoking FFmpeg.
- Never delete source recordings automatically.
