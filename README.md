# Playframe

Playframe turns gameplay recordings into short-form vertical video exports. A self-hosted Studio control plane coordinates a separate media worker. The worker stages footage on local SSD, discovers candidate moments, evaluates the recorded player's point of view, prepares and validates an edit, renders a master MP4, and verifies the export on shared storage.

## Current system

Playframe has three independent surfaces:

| Component | Location | Responsibility |
|---|---|---|
| Studio server | Self-hosted Linux host | Authenticated dashboard, SQLite control plane, settings, job orchestration, creative planning, approval, render and publishing queues |
| Worker | Separate Windows/WSL2 or Linux machine | Raw-folder scan, local staging, analysis, previews, FFmpeg render, shared-output promotion and YouTube transfer |
| Public website | Static files served by the homelab Pages/Caddy setup | Project information, privacy policy and terms; separate from Studio |

The active homelab pattern uses a Compose server on a homelab host and a separate Compose worker on the WSL2 laptop. The worker initiates outbound HTTPS requests; the server does not connect to the laptop.

## Production pipeline

1. **Intake:** the worker discovers supported video files in the raw folder, waits for a stable size/mtime window and registers each source idempotently.
2. **Staging:** the worker copies the source to local SSD scratch and verifies file size and SHA-256. The normal raw intake mount is read-only.
3. **Analysis:** Tesseract, FFmpeg scene-change/audio analysis and game profiles create candidate windows. GLM-OCR enriches selected candidate frames; Stage 3 vision independently assesses POV relevance and kill/assist attribution.
4. **Creative direction:** Stage 5 sends compact candidate evidence to OpenRouter. It does not send the source video, frames or audio.
5. **Review or autonomous validation:** Assisted mode creates a draft, source-cut previews and human review/approval. Autonomous mode requires every selected clip to pass the strict POV and plan-validation rules and records a separate machine-approval decision.
6. **Render:** a server-side rendering safety gate controls whether an approved plan can be queued. The worker renders a single 9:16 H.264 master and verifies the shared-output copy by size and SHA-256.
7. **Publishing:** YouTube Shorts has a separate OAuth/resumable-upload lifecycle. A verified export remains in Archive even if an upload fails. TikTok draft delivery is not implemented.

## AI providers and privacy

- **Stage 3 Local:** MiniCPM-V 4.7 1B runs through the laptop's existing Ollama service. Sampled frames stay on the worker machine.
- **Stage 3 Cloud:** the worker sends only selected compressed JPEG frames to the authenticated server proxy; the server calls OpenRouter using its private API key. The full source recording is not uploaded.
- **OCR enrichment:** GLM-OCR runs locally before the POV model in both Stage 3 modes. It enriches candidates already discovered by Tesseract; it does not create candidates or qualify them.
- **Stage 5 Creative Direction:** OpenRouter-only. It receives compact candidate metadata and evidence, not video, frames or audio.

The Stage 3 provider is selected in Studio Settings. Stage 5 has no Local provider option.

## Built-in game profiles

- **MLBB** — Mobile Legends: Bang Bang
- **CODM** — Call of Duty: Mobile
- **World War Z**
- **Left 4 Dead 2**
- **Generic** — unidentified or unsupported games

Auto-identification uses sampled OCR signatures first and the selected Stage 3 visual provider as a fallback when OCR is inconclusive. CODM identification includes corroborated lobby, mode/map, faction and medal cues. If evidence is insufficient, Playframe uses Generic. Game identity is separate from POV qualification: identifying a game does not prove that a candidate is a useful highlight.

## Important defaults

Defaults in source code are not a statement of the live values in a particular Studio database or private `.env`.

| Setting | Code default |
|---|---|
| Default game profile | Auto |
| Stage 3 provider | Local |
| Production mode | Assisted |
| Target runtime | 60 seconds |
| Output resolution | 1080 × 1920 |
| Music | Enabled |
| YouTube auto-upload | Disabled |
| YouTube visibility | Private |
| Server render gate | Disabled |

The render gate is an independent server environment setting: `PLAYFRAME_RENDERING_ENABLED`. Rendering does not start merely because a plan was created or approved.

## Documentation

- [Deployment and operations](docs/deployment.md) — split Compose configuration, setup, update and verification.
- [Architecture](docs/architecture.md) — component boundaries, lifecycle and data flow.
- [Worker protocol](docs/worker-protocol.md) — claims, leases, previews, autonomous planning, rendering and publishing.
- [Stage 3 providers](docs/stage3-vision-providers.md) — Local versus Cloud vision, limits and data flow.
- [POV intelligence](docs/pov-intelligence.md) — qualification, attribution and limitations.
- [Game profiles](docs/game-profiles.md) — detection, profile vocabulary and extension.
- [Local models](docs/local-models.md) — Ollama models and worker configuration.
- [Music library](docs/music-library.md) — sidecars, eligibility, previews and autonomous mixing.
- [Publishing](docs/publishing.md) — YouTube setup and TikTok status.
- [Security](docs/security.md) — browser and worker authentication, data boundaries.
- [Jarvis notifications](docs/production-notifications.md) — optional completion events.
- [Docker publishing](docs/docker-publishing.md) — CI and image tags.
- [Public website](docs/public-site.md) — static Pages deployment.

## Deployment configuration

The server and worker each have a tracked `docker-compose.yaml` and `.env.example`, plus a private untracked `.env`. Keep secrets and host paths out of Git.

- Server: `server/docker-compose.yaml`, `server/.env.example`, `server/.env`
- Worker: `worker/docker-compose.yaml`, `worker/.env.example`, `worker/.env`

See [Deployment](docs/deployment.md) before creating or updating either service. GitHub Actions builds two Linux/amd64 images: `ikoyski/playframe-server` and `ikoyski/playframe-worker`. The static website is not a Docker image.

## Scope and limitations

Candidate discovery is evidence-led and currently anchored by OCR events and audio activity; scene changes add context but do not create candidates by themselves. Sparse sampling can miss brief events. Vision scores are guardrails, not calibrated probabilities. Autonomous mode deliberately stops when no qualified candidates or rights-eligible music are available. See the POV and music guides before changing qualification or rights rules.
