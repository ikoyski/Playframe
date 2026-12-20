# Development roadmap

## Milestone 1 — Control plane and ingestion foundation

- [x] Initialize independent SavageEditor repository.
- [x] Define shared storage, worker and AI boundaries.
- [x] FastAPI control plane and SQLite job/worker registry.
- [x] Web dashboard for queue, worker health and settings.
- [x] Ryzen worker stable-file scanner and FFprobe validation.
- [x] Idempotent job registration.
- [x] Docker Compose deployment for util-pve.

## Milestone 2 — Worker execution and scratch lifecycle

- [x] Worker job claiming with expiring leases and heartbeat recovery.
- [x] Local SSD scratch-space checks and temporary-copy cleanup on failure.
- [x] Copy source to scratch; verify source stability, byte count, and SHA-256.
- [ ] Output upload to shared-pve; verify before completion.
- [ ] CPU-only render smoke test and NVENC capability test.
- [x] Linux-container worker install path.
- [ ] Windows-native worker install path.

## Milestone 3 — Analysis and highlight candidates

- [x] Sparse frame sampling with a bounded sample count.
- [x] FFmpeg scene-change timestamp extraction.
- [x] One-second audio activity analysis and peak detection.
- [x] Tesseract OCR for MLBB announcements and match-result phrases.
- [x] Heuristic candidate windows with evidence and confidence scores.
- [x] Structured candidate timeline stored in SQLite and surfaced in the dashboard.
- [ ] Optional speech transcription and scoreboard-specific OCR.
- [ ] Extend game profiles to CODM, WWZ and L4D2.
- [ ] Validate detection quality against a labelled gameplay test set.

## Milestone 4 — AI Creative Director

- OpenRouter provider adapter and model configuration.
- Send selected evidence only, with timestamps and game profile.
- Strict JSON schema for editing plans; validate before execution.
- Retry/fallback behavior and cost/usage logging.
- AI-selected highlight count and duration.

## Milestone 5 — Automated editing and rendering

- 9:16 reframing with HUD-safe crop rules.
- FFmpeg composition and per-clip effects.
- Captions, title cards, game labels and channel branding.
- Licensed/user-supplied music and sound-effect library.
- Separate TikTok and YouTube Shorts export presets.
- Quality validation and thumbnail generation.

## Milestone 6 — Notifications and operations

- Durable webhook outbox with event IDs, retries and signatures.
- Jarvis completion/failure notifications.
- Storage, queue, worker and render telemetry.
- Batch processing, retention settings and recovery tests.

## Acceptance criteria for first real-footage test

- A recording copied into the raw SMB folder is discovered only after it is stable.
- A repeated scan does not create duplicate jobs.
- Worker offline/restart does not lose source footage or job records.
- Laptop scratch is local and is not the permanent source of truth.
- A completed output is not announced until its upload has been verified.
- Jarvis outage does not block video production.
