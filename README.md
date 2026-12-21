# SavageEditor

AI-assisted, fully automated gameplay highlight and short-form video production.

SavageEditor watches a shared raw-footage folder, analyzes recordings, asks an AI creative director for an editing plan, and renders vertical videos on a separate worker machine. The homelab hosts the dashboard and control plane; the Ryzen laptop performs the resource-intensive media work using its local SSD and (when available) NVIDIA hardware encoding.

## Target games

- Mobile Legends: Bang Bang
- Call of Duty: Mobile
- World War Z
- Left 4 Dead 2
- Generic mode for other games

Game-specific profiles are extensions to a game-agnostic analysis pipeline.

## Deployment model

- **Control plane (`util-pve`)**: Web dashboard, API, SQLite, job queue, OpenRouter configuration, worker registry, and Jarvis webhook delivery.
- **Media storage (`shared-pve`)**: Raw recordings and final outputs.
- **Rendering worker (Ryzen laptop)**: Polls for jobs, copies source footage to local SSD scratch, analyzes/renders locally, uploads verified outputs, and reports status.
- **AI provider (optional)**: OpenRouter supplies structured creative decisions. Rendering itself remains deterministic and local to the worker.
- **Jarvis (optional)**: Receives outbound notifications only; SavageEditor does not depend on Jarvis.

## Dashboard access

The browser dashboard uses a shared-password login, matching the application authentication model used by Jarvis Command. Configure `SAVAGE_APP_PASSWORD_HASH` and `SAVAGE_SESSION_SECRET` in the private deployment `.env` file before starting the server. See [Dashboard security](docs/security.md) for secure generation instructions and details. Worker API calls remain independently protected by `SAVAGE_WORKER_TOKEN`; `/api/health` stays public for container health checks.

## Repository status

The control plane, ingestion, local gameplay analysis, creative planning, source-cut review and explicit human approval are implemented. An initial deterministic FFmpeg renderer now supports one vertical H.264 master export per approved plan, with verified output promotion to shared storage. Final rendering remains disabled by default behind `SAVAGE_RENDERING_ENABLED=false`; enabling it is a deliberate operator action after the laptop output mount is configured. Captions, title cards, music, thumbnails, separate platform encodes and completion notifications remain future work.

See [docs/architecture.md](docs/architecture.md) and [docs/roadmap.md](docs/roadmap.md).

## Docker images

GitHub Actions builds and publishes two images to Docker Hub:

- `ikoyski/savage-editor-server` — util-pve control plane and dashboard.
- `ikoyski/savage-editor-worker` — laptop-side scanner, analyzer, preview worker and approval-gated renderer.

Each successful push to `main` publishes `latest`, `main`, and `sha-<short-commit>` tags. Pull requests build both images for validation without publishing them.

Repository secrets required by the publishing workflow:
- `DOCKER_USERNAME`
- `DOCKER_PASSWORD` (Docker Hub access token)

The server Compose deployment pulls the published image. Deploy updates with:

```bash
docker compose pull
docker compose up -d
```

The worker image is published independently and will be deployed to the Ryzen laptop after its operating system, SMB mount and GPU access method are confirmed.