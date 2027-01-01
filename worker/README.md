# Playframe worker

The worker runs on the Ryzen laptop, initiates outbound requests to the Playframe control plane, and reads a locally mounted SMB raw folder. Do not point it at a UNC path inside the server container; the worker must see the shared-pve mount from the laptop.

## Current behavior

- Recursively scans the configured raw folder for supported video files.
- Waits until file size and modification time remain unchanged for the configured stability window.
- Validates media readability with FFprobe and registers jobs idempotently.
- Sends worker heartbeats and reports capabilities.
- Claims one queued job at a time using a server-side expiring lease.
- Copies the source to local SSD scratch without modifying the raw original.
- Verifies source stability, byte count, and SHA-256 of the scratch copy.
- Reports `staged` only after checksum verification.
- Claims the staged job again on the same worker, then runs local gameplay analysis.
- Uses FFmpeg/FFprobe for sparse frame sampling, scene changes and media metadata.
- Reads sampled UI text across the recording with Tesseract for broad event discovery, then applies the selected modular game profile's event vocabulary and creative context. An optional local GLM-OCR second pass enriches already-detected candidate peak frames with more detailed text recognition; it does not independently create candidates.
- Auto-identifies MLBB, CODM, World War Z or Left 4 Dead 2 only when explicit game branding/title signatures are visible; otherwise it uses Generic unless Studio's default game profile is explicitly set for new recordings.
- Measures one-second audio activity windows and combines independent signals into timestamped highlight candidates.
- Runs local GLM-OCR enrichment first, then Stage 3 POV vision sequentially. The POV provider is selected in Studio Settings: Local uses MiniCPM-V 4.7 1B through laptop Ollama; Cloud sends only shortlisted JPEG frames to the server's authenticated OpenRouter proxy. The worker still performs source-local video analysis and frame extraction in both modes.
- Records GLM-OCR text evidence separately from the POV classification, verdict, score, confidence, rationale and visible evidence. OCR text never overrides a POV verdict; unclear or unevaluated candidates remain unverified rather than being treated as good footage.
- Across all game profiles, separately attributes enemy/hostile-entity eliminations to the camera-following player. Confirmed player-caused eliminations receive first priority, confirmed assists second, and other qualified POV highlights remain eligible as supporting footage. This applies to opposing players and hostile NPCs; teammate-only kills and unrelated global announcements are never credited to the recorded player.
- Keeps full recordings on the worker. Local Stage 3 keeps sampled frames on the laptop; Cloud Stage 3 sends only shortlisted compressed JPEG frames through the authenticated server endpoint to OpenRouter. Successful structured results are cached on the server for 30 days (up to 2,000 entries) without retaining screenshots. Stage 5 receives compact candidate metadata only, never frames or source media.
- Saves the structured candidate timeline in the control-plane SQLite database.
- Polls for preview requests for its own staged jobs after analysis.
- Revalidates the job-scoped scratch path and source file size, then uses FFmpeg to create a 4–18-second review proxy with its longest edge capped at 640 pixels, preserving portrait or landscape orientation.
- Uploads only the low-resolution proxy through the worker-authenticated API; the control plane stores it under the persistent application data volume for authenticated browser playback.
- Removes the temporary local preview after upload. Raw SMB recordings remain read-only and are never sent to the AI provider or served from the control plane.
- Polls for final render requests only when `/media/output` is a writable mounted volume. The server independently keeps this queue disabled unless `PLAYFRAME_RENDERING_ENABLED=true` is explicitly configured.
- Before rendering, revalidates the job-scoped staged path, source size and SHA-256, then rechecks every approved cut and runtime constraint.
- Produces one 9:16 H.264 master MP4 using FFmpeg. The full gameplay image is fitted over a blurred background to avoid cropping HUD elements; approved clean/punch/cinematic grading, readable text overlays and cut/crossfade/flash/wipe/dip transitions are applied without accepting arbitrary filter commands.
- Adds the plan title, per-cut caption overlays and a cleaned closing-card suggestion when supplied. Original gameplay audio is loudness-normalized with short fades and transition crossfades. When configured, verified local-library music segments are mixed into the final master with optional gameplay-audio ducking; no synthetic sound effects are inserted.
- NVENC is tried only when available, with CPU x264 fallback. The worker image includes DejaVu Sans for deterministic FFmpeg text rendering.
- Copies the completed export into `.playframe-staging/<render_id>` on shared output, verifies the copy's byte count and SHA-256, reports a validated manifest, then promotes it into `<job_id>/<render_id>/`. The server marks completion only after final plan-version and approval checks.

**The creative-effects renderer creates a single master MP4.** It applies whitelisted visual presets, plan-driven captions, opening/closing text and approved transitions. When enabled, it mixes one to three selected tracks from the worker-local music library with the original gameplay audio; every selected file is revalidated against its sidecar rights declaration and file fingerprint before use. Game audio can be ducked beneath background music. No third-party tracks are downloaded and no synthetic sound effects are generated. Thumbnails and platform-specific transcodes remain future work. The server-side rendering switch defaults to off; approval alone never queues a render.

## Game profiles

The analyzer uses the shared game-profile registry rather than a game-specific processing pipeline. Built-in profiles are MLBB, Call of Duty: Mobile, World War Z, Left 4 Dead 2 and Generic. Each profile supplies its own OCR identity signatures, event phrases, highlight priorities, caption guidance and hashtag direction.

Studio's **Default game profile for new recordings** setting is sent with new jobs. Auto-detect is conservative: it requires a visible game title/signature in sampled OCR; otherwise the analyzer uses Generic. Select a specific title in Studio when the gameplay HUD does not show a recognizable title. Changing the default does not rewrite existing jobs or their saved profile.

The profile package and extension guide are documented in [Game profiles](../docs/game-profiles.md).

## Native run (Windows or Linux)

Install Python 3.11+, FFmpeg/FFprobe, and Tesseract OCR (English language data), then:

```powershell
cd worker
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:PLAYFRAME_API_URL = "<PLAYFRAME_SERVER_URL>"
$env:PLAYFRAME_WORKER_TOKEN = "<same-token-as-control-plane>"
$env:PLAYFRAME_WORKER_NAME = "SAM-LAPTOP-renderer"
$env:PLAYFRAME_RAW_DIR = "Z:\gameplay-channel\raw"
$env:PLAYFRAME_SCRATCH_DIR = "D:\Playframe\scratch"
python -m playframe_worker.agent
```

Set `PLAYFRAME_API_URL` to the exact browser/API origin of the selected Studio deployment, as supplied through private operator configuration. Do not copy internal homelab hostnames, IPs or ports into this public example. Use a unique, stable `PLAYFRAME_WORKER_NAME` for each machine. The generated worker ID is based on this name and remains stable across container recreation. On Linux, use the equivalent mount point and export the same variables.

## Container run

The included Dockerfile is a Linux worker image. Mount the host's SMB raw folder into `/media/raw:ro`, a local SSD directory into `/scratch`, and the shared `gameplay-channel/output` directory read-write into `/media/output`. Set `PLAYFRAME_OUTPUT_DIR=/media/output`. The worker refuses to claim final render work unless this output mount is present and writable, so it cannot accidentally save exports into ephemeral container storage. The WSL systemd unit should continue to verify `<SHARED_STORAGE_MOUNT>` is mounted before starting Docker.

For the Studio **Delete** action on failed jobs, also mount the same raw folder a second time at `/media/raw-delete:rw` and set `PLAYFRAME_RAW_DELETE_DIR=/media/raw-delete`. Keep the normal `/media/raw` intake mount read-only. The separate writable mount is used only after an authenticated operator explicitly deletes a failed job; before unlinking, the worker verifies that the raw file is still the exact registered file by size and modification timestamp. It removes only that one file, that job's SSD staging directory, its temporary source previews, and its failed-render staging directories. It never recursively clears the raw folder. If the raw file has changed, the worker refuses deletion and reports the cleanup error rather than removing a newer recording.

Example Compose mounts (retain the existing service name, environment and other mounts):

```yaml
environment:
  PLAYFRAME_MUSIC_DIR: /media/music
  PLAYFRAME_RAW_DELETE_DIR: /media/raw-delete
volumes:
  - /path/to/shared-storage/gameplay-channel/raw:/media/raw:ro
  - /path/to/shared-storage/gameplay-channel/raw:/media/raw-delete:rw
  - /path/to/shared-storage/gameplay-channel/music:/media/music:ro
  - <LOCAL_SSD_SCRATCH_DIR>:/scratch
  - /path/to/shared-storage/gameplay-channel/output:/media/output
```

The music source folder is read-only. The worker scans supported audio files and matching `<filename>.<extension>.json` sidecars, creates 20-second MP3 previews in scratch, and uploads only those previews to the control plane for authenticated dashboard playback. See [the music library guide](../docs/music-library.md) for the sidecar schema and rights eligibility rules. Configure the dashboard with the selected deployment's private host path; inside the worker container, the same music folder must be mounted at `/media/music`.

Set `PLAYFRAME_MIN_FREE_BYTES` to adjust the default 512 MiB scratch reserve when needed. The final-render queue is controlled separately by `PLAYFRAME_RENDERING_ENABLED` on the server and remains disabled by default.

### Local OCR and POV model configuration

POV assessment is performed by a vision-capable model running in the existing local Ollama service. The worker container connects outbound to that service; no GPU device passthrough into the worker container is required because inference runs in Ollama.

Add these variables to the worker's private runtime environment and pass them through the existing Compose service. The two models use the same Ollama endpoint in the example, but separate model names:

```yaml
environment:
  PLAYFRAME_POV_VISION_URL: ${PLAYFRAME_POV_VISION_URL:-}
  PLAYFRAME_POV_VISION_MODEL: ${PLAYFRAME_POV_VISION_MODEL:-}
  PLAYFRAME_POV_MAX_CANDIDATES: ${PLAYFRAME_POV_MAX_CANDIDATES:-12}
  PLAYFRAME_POV_VISION_TIMEOUT_SECONDS: ${PLAYFRAME_POV_VISION_TIMEOUT_SECONDS:-60}
  PLAYFRAME_OCR_VISION_URL: ${PLAYFRAME_OCR_VISION_URL:-}
  PLAYFRAME_OCR_VISION_MODEL: ${PLAYFRAME_OCR_VISION_MODEL:-}
  PLAYFRAME_OCR_VISION_MAX_CANDIDATES: ${PLAYFRAME_OCR_VISION_MAX_CANDIDATES:-12}
  PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS: ${PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS:-60}
```

For a worker container that can resolve the Ollama host as host.docker.internal, an example private .env configuration is:

```dotenv
PLAYFRAME_POV_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_POV_VISION_MODEL=openbmb/minicpm-v4.7:1b
PLAYFRAME_POV_MAX_CANDIDATES=12
PLAYFRAME_POV_VISION_TIMEOUT_SECONDS=60
PLAYFRAME_OCR_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_OCR_VISION_MODEL=glm-ocr:q8_0
PLAYFRAME_OCR_VISION_MAX_CANDIDATES=12
PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS=60
```

Use the exact installed Ollama model tag and an endpoint reachable from inside the worker container. On plain Linux Docker Engine, the existing Compose service may need `extra_hosts: ["host.docker.internal:host-gateway"]`; verify connectivity from the worker container rather than assuming the hostname resolves. Do not publish Ollama's port to the internet. If the endpoint or model is unavailable, analysis completes with unverified POV assessments. Assisted mode can still send candidates to human source review, but autonomous planning will not use unverified candidates.

Local mode uses the private `PLAYFRAME_POV_VISION_MODEL` value. The current SAM-LAPTOP deployment uses `openbmb/minicpm-v4.7:1b`; verify the exact installed tag with `ollama list`. GLM-OCR and Stage 3 POV inference now run sequentially to reduce contention on the RTX 2050 4 GB. Cloud mode uses the server-held OpenRouter key and sends only shortlisted JPEG frames through the authenticated server proxy. See [Stage 3 vision providers](../docs/stage3-vision-providers.md) and [Laptop inference models](../docs/local-models.md) for the provider flow, model requirements and limits. GPU passthrough and NVENC encoding are not required for analysis.

## Docker Compose deployment

For the container deployment, use the tracked [`docker-compose.yaml`](docker-compose.yaml) and create a private `.env` from [`.env.example`](.env.example). Run Compose from the repository root with explicit paths:

```bash
docker compose --env-file worker/.env -f worker/docker-compose.yaml config -q
docker compose --env-file worker/.env -f worker/docker-compose.yaml pull
docker compose --env-file worker/.env -f worker/docker-compose.yaml up -d
```

See [Deployment configuration](../docs/deployment.md) for required host mounts, environment variables, and the matching server configuration.
