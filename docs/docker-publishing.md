# Docker image publishing

SavageEditor publishes two independent Linux/amd64 images to Docker Hub.

| Component | Docker Hub image | Build context |
|---|---|---|
| Control plane | `ikoyski/savage-editor-server` | `server/` |
| Laptop worker | `ikoyski/savage-editor-worker` | `worker/` |

## GitHub Actions

Workflow: `.github/workflows/docker-publish.yml`

Triggers:
- Push to `main`: build and publish both images.
- Pull request targeting `main`: build both images but do not publish.
- Manual workflow dispatch: build and publish.

Required repository secrets:
- `DOCKER_USERNAME`: Docker Hub username.
- `DOCKER_PASSWORD`: Docker Hub personal access token with write permission.

Tags on the default branch:
- `latest`
- `main`
- `sha-<short-commit>`

Pull requests receive a temporary `pr-<number>` metadata tag for build reporting, but the workflow never pushes PR images.

Images are built for `linux/amd64`, matching the current util-pve and Ryzen laptop deployment targets. Add ARM64 only when an ARM worker or host is introduced and tested.

The workflow uses Docker Buildx, GitHub Actions layer cache, SBOM generation and minimal provenance metadata.

## util-pve deployment

The root Compose file references the published server image. From the checked-out deployment directory:

```bash
docker compose pull
docker compose up -d
docker compose logs -f savage-editor
```

To pin a specific commit image instead of `latest`, set `SAVAGE_EDITOR_TAG=sha-<short-commit>` in the deployment `.env` file.

## Worker deployment

The worker image is published independently. Do not install it on the Ryzen laptop until the laptop OS, SMB mount method, scratch SSD path and NVIDIA GPU access are confirmed. Existing Ollama is not part of this image and must remain untouched.
