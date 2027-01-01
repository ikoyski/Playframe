# Docker image publishing

Playframe publishes two independent Linux/amd64 images to Docker Hub. The public marketing website is static content deployed directly to the homelab Pages directory and is not built as a Docker image.

| Component | Docker Hub image | Build context |
|---|---|---|
| Studio control plane | `ikoyski/playframe-server` | `server/` |
| Laptop worker | `ikoyski/playframe-worker` | `worker/` |

## GitHub Actions

Workflow: `.github/workflows/docker-publish.yml`

A push to `main` or a pull request targeting `main` triggers the image workflow only when files under `server/`, `worker/`, or the workflow itself change. It builds the server and worker images. Pull requests build without publishing; pushes to `main` publish both images. Manual workflow dispatch also builds and publishes both images.

Website-only changes do not trigger Docker image builds. Deploy the static website files to the Pages directory on prod-pve separately; Caddy serves those files directly.

Required repository secrets:

- `DOCKER_USERNAME`: Docker Hub username.
- `DOCKER_PASSWORD`: Docker Hub access token with write permission.

The default-branch tags are `latest`, `main`, and `sha-<short-commit>`. Images target `linux/amd64`, matching the current server and laptop worker.

## Services and ports

The deployment manifests are separate: `server/docker-compose.yaml` runs only:

- `playframe-server`: authenticated Studio/API on `127.0.0.1:8100`.

The worker is deployed separately on the laptop using `worker/docker-compose.yaml`. Each service has its own `.env.example` and private, untracked `.env`. See [deployment configuration](deployment.md) for the exact commands and environment-file handling. The public website is served from the Pages directory by Caddy and has no Compose service or container port.

## Deployment

Publishing a Docker image does not deploy or certify the Studio service.

The current private homelab plan does not assign Playframe Studio to an LXC guest. The previous CT110 target was retired. Do not use the util-pve deployment commands below as evidence of current placement and do not move the service into CT102 `ai-pve` (which is assigned to Ollama, Open WebUI and n8n).

When an operator explicitly selects a target, the deployment owner must first provision:

- A dedicated project directory and private `.env` file.
- Persistent application data and a tested backup/restore path for the SQLite database and associated files.
- The intended loopback listener, guest-local Caddy route, TLS and firewall policy.
- Worker reachability to the API and read/write mounts for shared output.
- A rollback image tag/digest and a verified restore point.

Then follow the selected target guest's deployment runbook and record the exact image digest and end-to-end checks in the private infrastructure repository. Do not copy internal hostnames, IP addresses, storage paths or credentials into this public repository.

The laptop worker remains a separate deployment. Use a commit-specific tag when pinning the server/worker pair. Keep `PLAYFRAME_RENDERING_ENABLED=false` until the server-side approval and rendering gates have been accepted in the chosen deployment.
