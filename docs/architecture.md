# Playframe architecture

## Goals

Playframe is an autonomous gameplay-to-short-video production system. The user drops original recordings into a shared folder; the system discovers stable files, creates jobs, analyses gameplay, chooses highlights and an editing treatment, renders vertical exports on a dedicated worker, and stores the deliverables back on shared storage.

The system is independent of Jarvis-Command. Jarvis is an optional notification receiver only.

## Physical layout

- **Control plane — placement unassigned:** the FastAPI dashboard/API, SQLite, settings, job queue, worker registry and webhook outbox are packaged as the Studio service. The previous CT110 target has been retired; the current homelab plan does not assign this service to util-pve or CT102. A deployment location must be explicitly selected and documented before the server is started or migrated.
- **Media repository — shared storage:** an SMB share containing the `gameplay-channel` folders. Its server name, share path and mount point are deployment-specific and belong in private configuration.
- **Rendering worker — Ryzen laptop:** Watches the mounted SMB raw folder, uses its own SSD for scratch/intermediate media, and performs CPU/GPU media processing.
- **AI provider — OpenRouter (optional):** Supplies a structured creative plan from compact candidate IDs, timestamps, confidence and evidence labels. Source media, frames and audio remain on the laptop and are not uploaded in the creative-plan workflow.
- **Notification receiver — Jarvis (optional):** Receives an outbound event after outputs have been validated.

## Media paths

The initial folder contract is:

```text
gameplay-channel/
  raw/          # Original recordings; Playframe never modifies or deletes these
  processing/   # Optional shared job manifests / operator visibility
  output/       # Final TikTok and YouTube Shorts exports
  thumbnails/   # Final preview images
  failed/       # Optional copies of failed deliverables; originals remain in raw
  archive/      # Optional user-managed archive
```

The laptop mounts the share and exposes the raw and output locations to its worker. It copies each source to a local SSD scratch directory before frame extraction or rendering. Scratch files are disposable and are only removed after successful output upload and verification. Keep actual UNC paths, mountpoints and host filesystem paths out of public docs; store them in the selected deployment's private configuration.

## Processing lifecycle

1. Worker scans raw recursively and ignores partial/unsupported files.
2. File must keep the same size and modification time for the configured stability window.
3. Worker verifies media readability using FFprobe.
4. Worker registers a job with the control plane. Source path is relative to the configured raw root; no arbitrary host path is accepted by the API.
5. The control plane deduplicates by source path, size and modification timestamp.
6. A recently heartbeating worker claims the oldest queued job. The control plane assigns an expiring lease and increments the attempt count.
7. Worker checks local scratch capacity, verifies the raw source still matches the registered size and modification timestamp, then copies it to a job-specific scratch directory.
8. Worker hashes the source stream and independently hashes the staged copy. It reports `staged` only after byte count and SHA-256 match. Progress updates renew the lease; expired leases return abandoned staging jobs to the queue.
9. Analysis extracts sparse frames, FFmpeg scene-change timestamps, audio activity peaks and sampled UI text with Tesseract OCR. The modular profile registry conservatively identifies a title from visible branding when possible, otherwise uses Generic or the explicitly selected default profile. The selected profile extracts timestamped event vocabulary and supplies bounded creative guidance. Heuristic candidates combine profile events with audio and nearby scene evidence and are stored as structured JSON in SQLite. The worker then runs two local Ollama tasks concurrently: GLM-OCR enriches the peak-near candidate frame with recognized UI text, while MiniCPM-V inspects up to five chronological frames from the recorded POV and marks unrelated global events or ambiguous results conservatively. GLM-OCR text does not override the POV verdict or qualify a candidate. Autonomous planning is restricted to POV-qualified candidates; assisted mode retains unverified candidates for human source review. See [pov-intelligence.md](pov-intelligence.md) and [local-models.md](local-models.md) for the processing and laptop-model contracts.

**Highlight regeneration:** An operator may explicitly regenerate highlights for an analyzed recording. The control plane returns the job to the staged queue for the same worker that owns the verified local SSD copy, clears the old candidate analysis and invalidates its draft, previews and approval, then reruns local analysis without recopying or re-uploading the source. Completed exports remain untouched.

10. When an operator explicitly requests a plan from the dashboard, the control plane sends compact candidate metadata to OpenRouter. The request excludes video, sampled frames, images and audio. OpenRouter returns a strict JSON edit-plan draft; the control plane validates candidate IDs and every source cut range against the original analysis before saving the plan and provider usage metadata in SQLite.
11. The operator chooses a 45- or 60-second target. The Creative Director proposes a sequence with 4–18-second cuts, validates every cut against its source candidate window, and constrains total planned runtime to 80–100% of the selected target.
12. For each proposed cut, the control plane queues a preview request. The laptop worker claims it using its existing authenticated outbound connection, reads only the verified local SSD staging copy, and uses FFmpeg to create a low-resolution review proxy with its longest edge capped at 640 pixels, preserving source orientation. The proxy is uploaded to the control plane (16 MiB maximum); the raw source and full staged recording are never exposed through a browser endpoint.
13. The dashboard serves each proxy through the authenticated application session. The operator must review every cut and acknowledge each one. Approval is rejected by the API until all proposed cuts have a ready preview and every candidate ID is explicitly acknowledged. A rejected plan must be regenerated before it can be approved.
14. Review state is persisted separately from the AI plan. Regenerating a plan resets approval and marks older preview requests stale, preventing approval against previews from a different edit.
**Caption editing:** Caption overlays are operator-editable per clip. Saving a caption creates a new plan version and resets approval, but preserves ready source previews and source-cut acknowledgements because the reviewed time ranges did not change. An empty caption suppresses that clip's caption overlay.

15. Approval is a human review record only. It does not itself queue a render. Final rendering has a separate server-wide feature gate, `PLAYFRAME_RENDERING_ENABLED`, which defaults to `false`; the API rejects render queue requests and workers cannot claim renders while it is off.
16. When an operator deliberately enables the server gate and queues a render, the control plane revalidates the exact current approved plan, saved reviewer acknowledgements, ready previews, target runtime, candidate IDs and source timecodes. It snapshots the plan and approval timestamp in a durable render request tied to that plan version.
17. The same laptop worker that owns the verified staged source claims the render through its outbound bearer-authenticated connection. The worker rechecks the job-scoped scratch path, file size and SHA-256 before invoking FFmpeg. A plan regeneration, rejection, approval timestamp change or expired worker lease prevents a stale render from being finalized.
18. The renderer creates a single vertical 9:16 H.264 MP4 master using the approved cuts in plan order. The full gameplay frame is fitted over a blurred background rather than cropped, preserving the HUD. A strict enum in each cut selects clean/punch/cinematic grading and cut/crossfade/flash/wipe/dip-to-black transition behavior; the free-form transition note is display-only. Caption text is written to local text files and rendered through a fixed DejaVu font, never interpolated into FFmpeg filter syntax. A short opening title and a sanitized closing-card suggestion are overlaid in portrait-safe regions. CPU x264 is the fallback; NVENC is attempted only when the worker reports support. The output is probed for codec, dimensions, audio stream and duration.
19. The worker copies the export to a temporary directory on the shared output mount, verifies its byte count and SHA-256, reports its manifest to the authenticated control plane, then atomically promotes it to `output/<job_id>/<render_id>/`. Only after the promotion and final plan/approval checks does the server mark the render complete. The original raw recording is never modified.
20. The renderer preserves and normalizes original game audio, applies short segment fades, and crossfades audio at video transitions. When music is enabled and eligible assets are available, the Creative Director selects one to three segments from the worker-local music library. The worker revalidates each file and its rights metadata, mixes the selected tracks with gameplay audio, and ducks game audio when configured. No tracks are downloaded from third parties and no synthetic sound effects are generated. Thumbnail generation and platform-specific transcodes remain future work. The output remains one master MP4 with the selected platform targets recorded in its manifest.
21. The control plane emits a durable completion notification event; Jarvis delivery is optional, independently configured and retryable.

The current implementation covers steps 1–21, with the final-render server gate off by default. A `staged` job means only that a verified source copy exists on local scratch. An `analyzed` job has a heuristic candidate report. A creative plan remains untrusted until all source previews are ready and an operator approves the exact plan. A completed render means the shared output copy was checksum-verified by the worker and its manifest accepted by the control plane; it does not mean the video was published.

## Game profiles

Game profiles are pluggable evidence providers, not separate pipelines. The shared analyzer samples and reads OCR once; the selected profile contributes identity signatures, event vocabulary and creative guidance.

Built-in profiles and initial priorities:
- **Mobile Legends: Bang Bang (mlbb):** Maniac/Savage announcements, multi-kills, shutdowns, team fights, objectives and match results.
- **Call of Duty: Mobile (codm):** headshots, multi-kills, kill streaks, objective cues, clutch plays, MVP and match results.
- **World War Z (world_war_z):** swarm/horde cues, special-infected references, breaches, defense, rescues and extraction.
- **Left 4 Dead 2 (left_4_dead_2):** special-infected names, incapacitations, revives, rescues, safe-room pushes and co-op recoveries.
- **Generic (generic):** common mission/round results and non-game-specific activity evidence for other or unidentified titles.

Auto-identification is conservative and currently relies on explicit game branding or title abbreviations visible in sampled OCR. The Studio default-game-profile setting can select a fixed profile for new recordings when the title is not visible. If no supported identity is recognized and no manual default is configured, Generic is selected. A profile's OCR event phrases are timestamped evidence, not proof of a gameplay event. Candidate confidence remains heuristic and source-cut review/validation is unchanged.

See [game-profiles.md](game-profiles.md) for package layout, selection semantics, profile extension and test requirements.

## Publishing lifecycle

Publishing is a separate state machine from rendering. A completed render remains a verified export even if a platform upload is queued, delayed, or failed.

YouTube Shorts currently supports one connected channel, encrypted refresh-token storage in the server database, worker-claimed resumable uploads, persisted encrypted upload-session URLs, and processing-status polling. The worker checks the shared-output file size and SHA-256 against the verified render manifest before transfer. The server refreshes the OAuth token and gives only a short-lived access token to the worker for the claimed task. Manual Archive uploads and optional automatic uploads after finalization are supported; new uploads default to private visibility.

TikTok draft delivery is not active yet. It requires Content Posting API app approval and the video.upload scope, and the current TikTok sharing guidelines prohibit product branding/watermarks in uploaded content. Because the current master includes a PLAYFRAME watermark, TikTok needs a separate clean export variant before draft upload is enabled. An uploaded TikTok draft is completed and posted by the creator in TikTok; it is not an automatic public post.

See [publishing setup](publishing.md) for the required Google OAuth configuration and TikTok prerequisites.

## Resource policy

- One active render per laptop by default.
- Playframe does not deploy or manage a local LLM service. When POV assessment is enabled, the worker calls an already-running local Ollama vision model; if it is not configured or unavailable, candidates remain unverified and autonomous planning cannot use them. Do not start, stop, unload or reconfigure the user's existing Ollama service.
- OpenRouter creative-plan requests contain candidate metadata and short OCR labels only, not entire raw recordings, frames, images or audio. The control plane validates every proposed clip against the saved candidate window and target runtime before persistence.
- Source-cut previews are rendered on the laptop from its local staged copy, then uploaded as low-resolution proxies. Preview files are served only through the authenticated dashboard; raw footage is never proxied or exposed by the control plane.
- Preview uploads require the worker bearer token, a live worker lease, the current plan version and an MP4 payload no larger than 16 MiB.
- Final render queueing is a separate server-side feature flag and is disabled by default. Approval alone never starts work.
- Only the worker currently owning the verified local staged source can claim the render. Before encoding it rehashes the source; before finalization the server checks the exact plan version and approval timestamp again.
- The worker requires the shared `gameplay-channel/output` mount to be available and writable at `/media/output`. It will not claim a render if this bind mount is absent, avoiding accidental writes to ephemeral container storage.
- Render outputs are staged on shared storage, checksum-compared after copying, and promoted into a job/render-specific directory before the server marks completion.
- Check scratch free space before copying.
- Prefer NVENC when the installed FFmpeg build and NVIDIA driver expose it; fall back to CPU encoding.
- Worker reports capabilities (OS, FFmpeg, FFprobe, NVENC availability, free scratch space and output-mount state) to the control plane.
- If the worker is offline, raw footage remains untouched and queued work waits.

## Security and reliability

- Worker-to-control-plane calls use a bearer token; never log or return it.
- When a Studio target is selected, bind the control-plane container to host loopback and expose it only through that guest's approved HTTPS reverse proxy. No target guest is currently assigned in the homelab plan. The browser dashboard uses a shared-password session gate; see [Dashboard security](security.md).
- Keep OpenRouter and Jarvis secrets in environment variables or a secret manager, never in SQLite or browser-visible settings.
- Worker registration and job submission are idempotent.
- Job claims are serialized in SQLite; each active staging job is owned by one worker and protected by an expiring lease.
- Progress updates renew leases and refresh worker presence. Expired staging leases return to the intake queue; expired analysis leases return to staged on the same worker, because scratch files are machine-local.
- Worker source paths are resolved beneath the configured raw root; symlinks escaping that root are rejected.
- Browser preview, approval and render-queue APIs use the dashboard's authenticated session; worker preview and render claim/update APIs require the independent worker bearer token.
- Preview and render workers validate job-scoped scratch paths, cut durations and source file size before invoking FFmpeg. Final renders also require SHA-256 equality with the staged-source record.
- Output manifests are constrained to the matching job/render directory and validated for size, checksum format, H.264 codec, approved dimensions, duration and selected platform list.
- Never delete source recordings automatically.
