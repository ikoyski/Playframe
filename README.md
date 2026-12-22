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

**Publishing Pipeline** is the next milestone. It will track YouTube Shorts automatic publishing and TikTok draft delivery independently from export completion. Publishing is not activated by this rebrand.

## Game profiles

Playframe has pluggable profiles for Mobile Legends: Bang Bang (MLBB), Call of Duty: Mobile (CODM), World War Z, Left 4 Dead 2, and generic gameplay. Recordings can use conservative automatic OCR-signature detection or a manual per-recording profile override before analysis.

Automatic detection can identify distinctive MLBB, CODM, and Left 4 Dead 2 OCR cues; weak or ambiguous evidence falls back to generic activity scoring. World War Z can be selected manually, but its current profile still relies on generic scene/audio activity signals. Horde-density and special-zombie visual recognition, plus validation against a labelled footage set, remain future work.

Game-specific evidence and creative priorities are passed to the Creative Director. OCR signals remain heuristic evidence, not proof that an event occurred.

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
