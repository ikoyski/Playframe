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

## Repository status

Initial architecture and application foundation are being developed. The first milestone focuses on safe media ingestion, worker registration/heartbeats, job claiming, scratch-space management, and an operational dashboard. AI highlight detection and creative rendering will be added incrementally after the worker pipeline is validated with real footage.

See [docs/architecture.md](docs/architecture.md) and [docs/roadmap.md](docs/roadmap.md).