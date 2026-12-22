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

The root Compose file runs only:

- `playframe-server`: authenticated Studio/API on `127.0.0.1:8100`.

The worker is deployed separately on the laptop. The public website is served from the Pages directory by Caddy and has no Compose service or container port.

## Deployment

After a PR is merged and the server image has been published, update Studio from the deployment directory:

```bash
docker compose pull playframe-server
docker compose up -d playframe-server
sleep 2
docker compose ps
```

The laptop worker is updated separately using `ikoyski/playframe-worker:latest`. To pin an exact release, set `PLAYFRAME_IMAGE_TAG=sha-<short-commit>` in the private `.env` file.
