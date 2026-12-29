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

The current analyzer combines Mobile Legends: Bang Bang (MLBB)-specific OCR event phrases with generic activity signals. Its default `auto` profile is not yet a general-purpose game classifier: it runs MLBB phrase scanning plus generic activity detection. Other titles can be processed using generic evidence, but dedicated detection, highlight priorities, caption styles, and hashtag profiles for those games are future work.

The planned profile architecture keeps media analysis game-agnostic and applies per-game event vocabularies and creative guidance after a game is identified.

## Local-first media handling

- Raw footage remains in the user's source folder and is never modified.
- The worker copies source files to local SSD scratch and verifies the copy with size and SHA-256 checks.
- OpenRouter receives candidate metadata for creative planning, not raw recordings, frames, or audio.
- Final exports are verified before promotion to shared output storage.

## Deployment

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

Supported footage includes Mobile Legends: Bang Bang, Call of Duty: Mobile, World War Z, Left 4 Dead 2, and other games via generic activity signals. Game-specific profiles are being expanded; the README does not imply that full automatic game identification is already available.
