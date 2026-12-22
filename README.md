# Playframe

Playframe turns raw gameplay recordings into considered, vertical-ready highlight edits. It combines local media analysis, AI-assisted creative direction, source-cut review, approval-gated rendering, and verified exports.

The control plane runs on the homelab. A separate worker machine performs media analysis and rendering from a local SSD scratch directory. Original source files remain untouched.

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

The Docker Compose stack on util-pve runs the Studio control plane:

- `playframe-server` on host loopback port 8100.

The `playframe-worker` image is deployed separately on the laptop worker. The public website is not a container: its static files are deployed directly to the Pages directory on prod-pve and served by Caddy.

GitHub Actions builds and publishes two Docker Hub images:

- `ikoyski/playframe-server`
- `ikoyski/playframe-worker`

Changes under `server/` or `worker/` trigger the image workflow. Website-only changes do not build or publish Docker images. Each successful push to `main` publishes `latest`, `main`, and a commit-specific tag. Pull requests build the two images without publishing them.

Required GitHub repository secrets:

- `DOCKER_USERNAME`
- `DOCKER_PASSWORD` (Docker Hub access token)

Studio authentication uses `PLAYFRAME_APP_PASSWORD_HASH` and `PLAYFRAME_SESSION_SECRET`. Worker requests use `PLAYFRAME_WORKER_TOKEN`. See [docs/security.md](docs/security.md), [docs/architecture.md](docs/architecture.md), and [docs/docker-publishing.md](docs/docker-publishing.md).

## Game footage

Supported footage includes Mobile Legends: Bang Bang, Call of Duty: Mobile, World War Z, Left 4 Dead 2, and other games via generic activity signals. Game-specific profiles are being expanded; the README does not imply that full automatic game identification is already available.
