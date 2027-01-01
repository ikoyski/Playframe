# Playframe architecture

## System boundaries

Playframe separates orchestration from media execution. The server owns job state and decisions; the worker owns local media processing and the shared output mount.

| Component | Runs on | Owns |
|---|---|---|
| Studio server | Self-hosted Linux host | FastAPI app, authenticated dashboard, SQLite database, settings, job/worker registry, autonomous state, render/publish queues, preview cache and notification outbox |
| Worker | Separate WSL2 laptop or Linux host | Raw-folder scan, local SSD staging, FFmpeg/FFprobe, Tesseract, Ollama calls, source previews, final rendering and YouTube transfer |
| Shared storage | Operator-managed SMB/NAS | Raw recordings, music library and verified exports |
| Ollama | Existing worker host service | Local MiniCPM-V POV/game detection and GLM-OCR enrichment |
| OpenRouter | Remote provider, called from server | Stage 5 Creative Direction; optionally Stage 3 Cloud vision |
| Jarvis Command | Optional external receiver | Completion/failure notifications |
| Public website | Static Pages directory and Caddy | Marketing, privacy and terms pages; no Studio API or media access |

The worker initiates the network connections to Studio. The server does not SSH into the worker or require an inbound laptop port. The public website is not part of the Studio Docker Compose project.

## Storage boundaries

The worker sees the shared media folders through host mounts:

| Container path | Access | Purpose |
|---|---|---|
| `/media/raw` | Read-only | Intake and original recordings |
| `/media/raw-delete` | Read-write, separate mount | Only the explicit, operator-requested Delete operation for an eligible failed job |
| `/media/music` | Read-only | Audio source files and rights sidecars |
| `/scratch` | Read-write, local SSD | Staged recordings, temporary frames, music previews and render intermediates |
| `/media/output` | Read-write | Staged and verified master exports |

The server does not mount the raw, music or output shares. The server's named volume `playframe_data` stores SQLite and application-managed preview/cache data. Preserve it across container updates.

Raw footage is not modified during normal intake, analysis, preview or rendering. An operator may explicitly delete an eligible failed job from Studio. That action queues a worker cleanup; the worker checks the registered source size and modification time before unlinking that exact source and its job-owned temporary files. If the source identity changed, deletion is refused.

## End-to-end lifecycle

### 1. Intake and source verification

1. The worker recursively scans its configured raw directory for supported video files.
2. A file must remain unchanged for `PLAYFRAME_STABILITY_SECONDS` (default 45 seconds).
3. FFprobe verifies that the file contains a readable video stream and valid duration.
4. The worker registers a relative path, size and modification time with Studio.
5. Studio derives an idempotent source fingerprint from path, size and modification time. Repeated scans of the same unchanged source do not create duplicate jobs.

### 2. Staging and lease ownership

1. Studio queues the job and makes it claimable by a recently heartbeating worker.
2. The worker checks the source path is inside the raw root, confirms source identity and checks local scratch capacity.
3. The worker copies the file to a job-specific scratch path, calculates SHA-256 while copying, then independently hashes the staged copy.
4. Studio receives `staged` only after path, size and SHA-256 checks pass.
5. The same worker must own the local staged copy for later analysis, preview and render work. Staging and analysis use expiring leases; an abandoned analysis job returns to `staged` for that same worker.

The default job lease is 900 seconds; the default render lease is 1800 seconds. Both are configurable within server-enforced bounds. Progress updates renew active leases.

### 3. Candidate discovery and Stage 3

The worker probes media, samples frames at a normal interval of about three seconds (bounded by 360 frames), runs Tesseract OCR, detects FFmpeg scene changes and measures one-second audio activity. OCR event cues and audio peaks create candidate anchors; nearby scene-change timestamps add context. Scene changes alone do not create candidates. Candidate windows are heuristic suggestions, not calibrated highlight probabilities.

Game identity is resolved from OCR signatures first, with visual fallback through the selected Stage 3 provider when OCR is inconclusive. The selected profile supplies event patterns and game-specific creative guidance.

The worker then runs these model tasks sequentially:

1. **GLM-OCR enrichment:** reads one peak-near frame for selected candidates already found by Tesseract/audio. It adds supplemental OCR text; it does not create candidates or qualify footage.
2. **Stage 3 POV vision:** evaluates candidate-frame groups and records classification, deterministic score, verdict, visible evidence and separate kill/assist attribution.

Local and Cloud Stage 3 use the same qualification rules. Local uses the worker's Ollama model; Cloud sends selected JPEG frames through the authenticated server proxy to OpenRouter. Full source MP4s are never uploaded to either vision path.

### 4. Creative direction and production modes

Stage 5 always runs on the server through OpenRouter. It receives compact candidate metadata, timestamps, game-profile context, short OCR labels and POV assessment summaries. It does not receive images, raw video or audio.

The target duration is 45 or 60 seconds. Individual clips must be 4–18 seconds; total edit duration must be at least 80% and no more than 100% plus 0.5 seconds of the target. Plans must use real candidate IDs and source ranges, preserve outcome-priority rules and pass deterministic server validation. A runtime-invalid response receives one corrective retry. A retry cannot weaken POV qualification or invent source timecodes.

**Assisted mode** is the code default:
- A user requests a creative plan after analysis.
- The user reviews low-resolution source-cut previews generated by the worker.
- Each proposed cut must be acknowledged before the user can approve the plan.
- Approval records review but does not itself queue a render.
- The user explicitly requests rendering, subject to the server render gate.

**Autonomous mode** is an optional Studio setting:
- The worker calls the autonomous-advance endpoint after processing.
- Stage 5 generates a plan; the server requires every selected clip to be POV-qualified and checks the plan, candidate ranges, runtime and music eligibility.
- A machine-approval decision is recorded separately from human review.
- If `PLAYFRAME_RENDERING_ENABLED=false`, the approved job waits behind the render safety lock. If the gate is enabled, the approved plan may be queued automatically.

### 5. Render and export verification

The worker claims a render only when `/media/output` is a real, writable mount. It revalidates the staged path, source size and SHA-256, then builds a single 9:16 H.264 master MP4.

The renderer:
- Fits the complete gameplay frame over a blurred background rather than cropping the HUD.
- Uses approved clean/punch/cinematic visual presets and whitelisted cut/crossfade/flash/wipe/dip-to-black transitions.
- Adds opening/title text, clip captions and a sanitized closing card.
- Normalizes and fades original gameplay audio, with audio crossfades at visual transitions.
- Mixes approved music selections when present, with optional game-audio ducking.
- Uses NVENC when available; otherwise it falls back to CPU x264.

The worker first writes to a render-specific temporary directory under the shared output mount. It verifies the final copy's byte count and SHA-256, reports a manifest to Studio and promotes the file to a job/render-specific folder. Studio marks the render complete only after the manifest and current plan/approval checks pass.

A completed render means a verified master export exists. It does not mean a platform upload succeeded.

### 6. Publishing and notifications

Publishing has a separate lifecycle. YouTube Shorts supports OAuth connection, encrypted refresh-token and resumable-session storage, worker-claimed resumable upload, processing-status polling, manual Archive upload and optional automatic upload after verified export. New uploads default to Private. A failed upload does not invalidate the verified export.

TikTok draft delivery is not implemented. Jarvis notifications are optional; Playframe writes notification events to a SQLite outbox and retries delivery independently from rendering.

## Game profiles

Built-in profiles are MLBB, CODM, World War Z, Left 4 Dead 2 and Generic. Each profile supplies identification signatures, OCR event vocabulary, highlight priorities, caption guidance and hashtag direction. Profile choice does not alter the shared pipeline.

Auto-identification uses OCR first and selected-provider visual fallback second. It requires distinctive evidence; unsupported or uncertain titles use Generic unless a specific default profile was selected in Studio for new recordings. The job's saved profile is retained when that recording is reprocessed.

## Trust and data flow

| Operation | Data sent outside the worker |
|---|---|
| Job registration and progress | Relative source identity, file size/time, hashes, progress and structured analysis report |
| Local Stage 3 | No sampled frame leaves the worker for vision inference |
| Cloud Stage 3 | Selected compressed JPEG frames only, through the authenticated server to OpenRouter |
| Stage 5 | Compact candidate metadata and assessment/evidence summaries only |
| Source-cut review | Short, low-resolution MP4 proxies uploaded to Studio for authenticated review |
| Music catalog | Metadata and short MP3 preview files; full music sources stay on shared storage |
| YouTube publishing | Verified master MP4 sent to YouTube from the worker using the upload task's short-lived access token |
| Jarvis event | Small event/status metadata; no video contents |

The Stage 3 Cloud vision cache stores structured model output and usage metadata for 30 days, capped at 2,000 entries. It does not store screenshots. See [Stage 3 providers](stage3-vision-providers.md), [POV intelligence](pov-intelligence.md) and [Security](security.md).

## Defaults are not live configuration

Code defaults include Local Stage 3, Assisted production, a 60-second target, 1080 × 1920, music enabled, YouTube auto-upload disabled, Private YouTube visibility and a disabled render gate. The database settings and private server/worker environment files determine the live behavior of an installation.
