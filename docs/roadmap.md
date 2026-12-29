# Development roadmap

> **Current deployment status (2026-12-29):** Playframe Studio remains a packaged self-hosted service, but the current homelab plan assigns it no active guest target. The earlier util-pve/CT110 deployment target was retired. Do not interpret the completed historical Compose milestone below as an active deployment. The laptop worker and shared raw/output workflow remain separate; a new server target requires an explicit placement and deployment decision.

## Milestone 1 — Control plane and ingestion foundation

- [x] Initialize independent Playframe repository.
- [x] Define shared storage, worker and AI boundaries.
- [x] FastAPI control plane and SQLite job/worker registry.
- [x] Web dashboard for queue, worker health and settings.
- [x] Ryzen worker stable-file scanner and FFprobe validation.
- [x] Idempotent job registration.
- [x] Historical Docker Compose deployment was created for util-pve (retired target; not the current Studio placement).

## Milestone 2 — Worker execution and scratch lifecycle

- [x] Worker job claiming with expiring leases and heartbeat recovery.
- [x] Local SSD scratch-space checks and temporary-copy cleanup on failure.
- [x] Copy source to scratch; verify source stability, byte count, and SHA-256.
- [x] Promote an approved render to shared-pve output using a staged copy and byte-count/SHA-256 verification before completion.
- [ ] CPU-only real-footage render smoke test and NVENC hardware capability test.
- [x] Linux-container worker install path.
- [ ] Windows-native worker install path.

## Milestone 3 — Analysis and highlight candidates

- [x] Sparse frame sampling with a bounded sample count.
- [x] FFmpeg scene-change timestamp extraction.
- [x] One-second audio activity analysis and peak detection.
- [x] Profile-aware Tesseract OCR for MLBB, CODM, World War Z, Left 4 Dead 2 and Generic gameplay cues.
- [x] Heuristic candidate windows with evidence and confidence scores.
- [x] Structured candidate timeline stored in SQLite and surfaced in the dashboard.
- [ ] Optional speech transcription and scoreboard-specific OCR.
- [x] Extend the shared analyzer with modular CODM, WWZ, L4D2 and Generic game profiles.
- [ ] Validate detection quality against a labelled gameplay test set.

## Milestone 4 — AI Creative Director

- [x] OpenRouter Chat Completions adapter using the configured model.
- [x] Send compact candidate evidence, timestamps and game profile only; never send footage, frames or audio.
- [x] Strict JSON Schema response and server-side validation.
- [x] Reject unknown candidate IDs, duplicate candidates, and source cut points outside detected candidate windows.
- [x] Persist draft plans and provider model/token/cost usage in SQLite.
- [x] Configurable 45- or 60-second target runtime; validate complete plan runtime at 80–100% of target.
- [x] Constrain each selected source cut to 4–18 seconds and prompt for concise 8–14 second edits.
- [x] Generate low-resolution source-cut preview proxies locally on the laptop worker; upload only the short proxy to the authenticated control plane.
- [x] Require every proposed cut to have a ready preview and explicit per-cut human acknowledgement before approval.
- [x] Persist approved/rejected review state; regenerating a plan resets approval and invalidates stale previews.
- [ ] Add bounded retry/fallback behavior and configurable spend limits.
- [x] Keep rendering and publishing disabled; approval does not queue or start a render.

## Milestone 5 — Automated editing and rendering

- [x] Server-side rendering feature gate, disabled by default; only a current approved plan can enter the render queue.
- [x] Worker verifies the staged source checksum again before rendering.
- [x] Initial FFmpeg 9:16 H.264 master export with HUD-safe fit over a blurred background and original game audio.
- [x] Validate export codec, dimensions and duration; verify shared-output copy checksum before promotion and completion.
- [ ] Real-footage CPU render smoke test and NVENC hardware test on SAM-LAPTOP.
- [x] Per-clip clean/punch/cinematic grading and HUD-safe sharpening.
- [x] Plan-driven caption overlays, Playframe label, opening title and closing-card overlay.
- [x] Whitelisted cut, crossfade, flash, wipe and dip-to-black transitions.
- [x] Normalize/fade original gameplay audio and crossfade audio at transitions.
- [x] Worker-local, user-supplied music library with rights metadata and platform eligibility checks.
- [ ] Separate platform-specific TikTok and YouTube Shorts encodes.
- [ ] Thumbnail generation and visual export review.

## Milestone 6 — Notifications and operations

- [x] Durable webhook outbox with event IDs, retries and signatures.
- [x] Jarvis completion/failure notifications.
- [ ] Storage, queue, worker and render telemetry.
- [ ] Batch processing, retention settings and recovery tests.

## Milestone 7 — Platform publishing

- [x] Separate publish-request lifecycle from verified render completion.
- [x] YouTube OAuth connection with encrypted refresh-token storage.
- [x] Resumable YouTube Shorts upload from the worker's shared-output mount.
- [x] Persist upload sessions and recover interrupted transfers.
- [x] Poll YouTube processing status and expose upload state in Archive.
- [x] Manual upload from Archive and optional automatic upload after verified export.
- [x] Private-by-default YouTube visibility, with explicit unlisted/public choices.
- [ ] TikTok Content Posting API app eligibility, review and video.upload authorization.
- [ ] TikTok watermark-free export variant and draft upload to creator inbox.
- [ ] Platform-specific titles, descriptions, thumbnail generation and upload analytics.

## Acceptance criteria for first real-footage test

- A recording copied into the raw SMB folder is discovered only after it is stable.
- A repeated scan does not create duplicate jobs.
- Worker offline/restart does not lose source footage or job records.
- Laptop scratch is local and is not the permanent source of truth.
- A verified export remains in Archive independently of publishing; a YouTube request is marked complete only after YouTube processing succeeds.
- Jarvis outage does not block video production.
