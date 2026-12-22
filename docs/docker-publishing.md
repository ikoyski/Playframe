# Docker image publishing

Playframe publishes three independent Linux/amd64 images to Docker Hub.

| Component | Docker Hub image | Build context |
|---|---|---|
| Studio control plane | `ikoyski/playframe-server` | `server/` |
| Laptop worker | `ikoyski/playframe-worker` | `worker/` |
| Public marketing site | `ikoyski/playframe-site` | `website/` |

## GitHub Actions

Workflow: `.github/workflows/docker-publish.yml`

A push to `main` builds and publishes all three images. Pull requests build all three images without publishing. Manual workflow dispatch also builds and publishes.

Required repository secrets:

- `DOCKER_USERNAME`: Docker Hub username.
- `DOCKER_PASSWORD`: Docker Hub access token with write permission.

The default-branch tags are `latest`, `main`, and `sha-<short-commit>`. Images target `linux/amd64`, matching the current server and laptop worker.

## Services and ports

The root Compose file runs:

- `playframe-server`: authenticated Studio/API on `127.0.0.1:8100`.
- `playframe-site`: public marketing site on `127.0.0.1:8101`.

Keep the Caddy routes separate. The public hostname should reverse-proxy to port 8101. The existing private Studio hostname should continue to reverse-proxy to port 8100 until a dedicated Studio hostname is configured.

## Deployment

After a PR is merged and the three images have been published, run from the deployment directory:

```bash
docker compose pull
docker compose up -d
sleep 2
docker compose ps
```

To pin an exact release, set `PLAYFRAME_IMAGE_TAG=sha-<short-commit>` in the private `.env` file.
