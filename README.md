# Playframe

Playframe turns raw gameplay recordings into considered, vertical-ready highlight edits. It combines local media analysis, AI-assisted creative direction, source-cut review, approval-gated rendering, and verified exports.

The control plane is a self-hosted service, while a separate worker machine performs media analysis and rendering from a local SSD scratch directory. In the current private homelab deployment plan, the Studio server has no assigned LXC target; do not infer that it is running on util-pve or move it to another guest without an explicit placement decision. Original source files remain untouched.

## Product surfaces

- **Public website (`website/`)** — static marketing pages deployed directly to the homelab Pages directory and served by Caddy, independently from Studio and Docker.
- **Playframe Studio (`server/`)** — authenticated dashboard, control plane, job orchestration, settings, and archive.
- **Playframe Worker (`worker/playframe_worker/`)** — laptop-side ingestion, local analysis, preview, and rendering.
- **Shared storage** — original recordings, music assets, and verified exports.

## Pipelines

**Production Pipeline** tracks a recording from raw intake through staging, local analysis, creative direction, rendering, and a verified master export.

**Publishing Pipeline** tracks platform delivery independently from export completion. YouTube Shorts supports OAuth channel connection, resumable upload, processing status, Archive retry, and optional automatic uploads after verified export. TikTok draft delivery remains planned until app eligibility is confirmed and a watermark-free export variant is available.

## Game profiles

Playframe now uses a modular profile registry with a shared game-agnostic analysis pipeline. Built-in profiles are:

- **Mobile Legends: Bang Bang (mlbb)** — multi-kills, Maniac/Savage, shutdowns, objectives and match-result OCR cues.
- **Call of Duty: Mobile (codm)** — headshots, multi-kills, streaks, objective cues, MVP and match-result OCR cues.
- **World War Z (world_war_z)** — swarm/horde, special-infected, defense, rescue and extraction cues.
- **Left 4 Dead 2 (left_4_dead_2)** — special-infected, incapacitation, revive, rescue and safe-room cues.
- **Generic (generic)** — neutral activity and common mission/round cues for other games.

Profiles contribute event vocabularies, highlight priorities, caption guidance and hashtag direction to the same analyzer and Creative Director. The Studio setting **Default game profile for new recordings** supports conservative OCR-based auto-identification or an explicit profile selection. Auto-identification currently requires visible game branding or an unambiguous title abbreviation in sampled OCR; when it cannot identify the title, Playframe safely falls back to Generic. This is not a trained visual game classifier, and OCR-derived events are evidence candidates rather than guaranteed detections.

See [docs/game-profiles.md](docs/game-profiles.md) for the profile contract, selection behavior and extension guide. See [docs/local-models.md](docs/local-models.md) for the exact laptop-worker Ollama models, their responsibilities and GPU-only validation.

YouTube Shorts publishing is implemented as a distinct pipeline: connect a channel through OAuth, upload verified exports manually from Archive, or enable optional automatic uploads after export verification. Upload sessions are resumable, processing status is tracked in Archive, and new uploads default to Private. TikTok draft delivery remains unavailable pending app eligibility and a watermark-free export variant. See [docs/publishing.md](docs/publishing.md) for setup and operational details.
## Local-first media handling

- Raw footage remains in the user's source folder and is never modified.
- The worker copies source files to local SSD scratch and verifies the copy with size and SHA-256 checks.
- OpenRouter receives candidate metadata for creative planning, not raw recordings, frames, or audio.
- Final exports are verified before promotion to shared output storage.

## Deployment

Deployment configuration is maintained separately for the Studio server and laptop worker. Each has its own tracked `docker-compose.yaml` and `.env.example`, plus a private untracked `.env`. See [Deployment configuration](docs/deployment.md) for setup, validation and service-specific commands.

The application produces two Docker images, but image publication does not establish a running homelab deployment.

- **Studio server:** available as `ikoyski/playframe-server`. Its current private homelab LXC target is unassigned after the former CT110 plan was retired. Do not describe it as deployed on util-pve and do not place it in CT102 `ai-pve` by assumption.
- **Laptop worker:** available as `ikoyski/playframe-worker`; it remains a separate laptop-side deployment that initiates outbound requests to the configured Studio API.
- **Public website:** static files are deployed independently to the Pages directory on prod-pve and served by Caddy. It is not a Docker container.
- **Shared data:** raw footage, music and verified exports remain on shared storage. The worker uses local SSD scratch for staging and rendering.

GitHub Actions builds the server and worker images:

- `ikoyski/playframe-server`
- `ikoyski/playframe-worker`

Changes under `server/` or `worker/` trigger the image workflow. Website-only changes do not build or publish Docker images. Successful pushes to `main` publish default and commit-specific tags; pull requests build without publishing.

Required GitHub repository secrets:

- `DOCKER_USERNAME`
- `DOCKER_PASSWORD` (Docker Hub access token)

Studio authentication uses `PLAYFRAME_APP_PASSWORD_HASH` and `PLAYFRAME_SESSION_SECRET`. Worker requests use `PLAYFRAME_WORKER_TOKEN`. Keep runtime values and private storage paths in the selected deployment's protected configuration; never commit them.

Before deploying Studio, explicitly assign a target guest or host, provision persistent data/backup paths, firewall and ingress, then update the private deployment documentation. Keep `PLAYFRAME_RENDERING_ENABLED=false` until the approval-gated production workflow has passed its own acceptance checks. Read [docs/architecture.md](docs/architecture.md), [docs/security.md](docs/security.md), [docs/docker-publishing.md](docs/docker-publishing.md) and [docs/production-notifications.md](docs/production-notifications.md).

## Game footage

The built-in profiles cover Mobile Legends: Bang Bang, Call of Duty: Mobile, World War Z and Left 4 Dead 2, with Generic analysis for other titles. Profile-specific OCR event cues and creative direction are implemented; automatic identity recognition remains conservative and depends on title branding or a clear abbreviation being visible in sampled OCR. See [Game profiles](docs/game-profiles.md) for the current behavior and limitations. See [POV-aware footage intelligence](docs/pov-intelligence.md) for local vision evaluation, qualification rules and worker configuration.
