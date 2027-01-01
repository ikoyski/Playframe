# Product status and remaining work

This page records the current capability boundary, not a dated project schedule. The source code, tests and release history are authoritative for exact implementation details.

## Implemented

### Intake, staging and control plane
- Separate Studio server and laptop worker Compose deployments.
- Authenticated dashboard, SQLite job registry, worker heartbeat and expiring claims.
- Stable-file scanning and idempotent source registration.
- Local SSD staging with source-identity, byte-count and SHA-256 verification.
- Worker-owned staged-file recovery after an expired analysis lease.
- Explicit failed-job deletion with path and source-identity verification.

### Analysis and game profiles
- FFprobe media inspection, bounded sparse frame sampling and Tesseract OCR.
- FFmpeg scene-change detection and one-second audio-activity analysis.
- Candidate windows built from OCR/audio anchors; nearby scene changes enrich windows but do not create candidates alone.
- Modular profiles for MLBB, CODM, World War Z, Left 4 Dead 2 and Generic.
- OCR-based game identity with visual fallback through the selected Stage 3 provider.
- GLM-OCR candidate enrichment and Local/Cloud POV vision, sharing the same deterministic qualification rules.
- Separate POV relevance and kill/assist attribution, with kill > assist > other qualified highlight priority.

### Creative direction, review and rendering
- OpenRouter-only Stage 5 Creative Director with strict schema, evidence and source-window validation.
- 45- or 60-second target runtime and 4–18-second clip windows.
- One corrective retry for runtime-invalid creative plans.
- Assisted draft review with source-cut preview proxies, per-cut acknowledgement and human approval.
- Optional Autonomous mode with server-side POV, plan, runtime and music validation plus machine-approval records.
- Separate server-side render safety gate.
- Single 9:16 H.264 master export, HUD-safe fit background, approved visual effects/transitions, captions, original audio and eligible music.
- Staged shared-output copy, SHA-256 verification and final export manifest.

### Operations and publishing
- Optional Jarvis notifications using a durable SQLite outbox.
- Rights-declared music catalog and preview system, with autonomous mood-based selection and render-time revalidation.
- YouTube channel OAuth, encrypted refresh/session data, resumable worker upload, processing polling, manual Archive upload and optional automatic upload after verified export.
- Public marketing website deployed as independent static files through the Pages/Caddy setup.
- CI tests, Compose validation and separate server/worker Docker image builds.

## Current defaults and operating constraints

Source defaults are:
- Stage 3 provider: Local
- Production mode: Assisted
- Game profile: Auto
- Target duration: 60 seconds
- Render quality: 1080 × 1920
- Music enabled
- YouTube auto-upload disabled
- YouTube visibility: Private
- Server render gate: disabled

An installation's Studio database and private environment files can override these defaults.

## Known limitations

- Candidate discovery is still anchored by OCR events and audio peaks. Interesting actions with no visible OCR/audio trigger may never become candidates.
- Sparse sampling (normally about three seconds between frames) can miss brief gameplay events.
- Local and Cloud POV have different candidate limits: Local defaults to 12; Cloud defaults to four. Candidates outside those limits remain unverified.
- Vision confidence is not a calibrated probability. Human inspection and real-footage calibration remain important, especially for unfamiliar games and modes.
- Automatic game identification may fall back to Generic when OCR/visual evidence is weak or the title is unsupported.
- The renderer creates one master MP4. Separate platform-specific transcodes and thumbnail generation are not implemented.
- TikTok draft delivery is not implemented. YouTube Shorts is the active publishing integration.
- Operational observability, broader retention controls and labeled game-detection/POV test corpora remain areas for improvement.

## Acceptance criteria for changes

A change to the production pipeline should be validated against real or representative recordings and must:
- Preserve the original footage during normal processing.
- Avoid attributing teammate/global events to the recorded player.
- Keep uncertain POV candidates unverified rather than forcing qualification.
- Keep all edit cuts inside detected source windows and duration/runtime limits.
- Keep music eligibility tied to operator-verified rights and the selected platforms.
- Verify the rendered shared-storage copy before marking an export completed.
- Keep publishing state independent from verified export state.
