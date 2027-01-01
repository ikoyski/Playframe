# Docker image publishing

Playframe publishes two independent Linux/amd64 application images. The public website is static content deployed separately and is not built or published by the Docker workflow.

| Component | Image | Build context |
|---|---|---|
| Studio server | `ikoyski/playframe-server` | `server/` |
| Worker | `ikoyski/playframe-worker` | `worker/` |

## GitHub Actions workflows

### Playframe CI

Workflow: `.github/workflows/ci.yml`

Runs on pull requests and pushes to `main`. It:
1. Installs server and worker Python requirements using Python 3.12.
2. Compiles Python modules.
3. Validates both Compose manifests against their tracked example environment files.
4. Runs `python -m unittest discover -s tests -v`.

### Build and publish Playframe images

Workflow: `.github/workflows/docker-publish.yml`

Triggers:
- Push to `main` when files under `server/**`, `worker/**` or the workflow itself change.
- Pull request targeting `main` when those paths change.
- Manual workflow dispatch.

Pull requests build both images but do not publish. A push to `main` builds and publishes both images. Changes confined to the root README, `docs/` or `website/` do not trigger this image workflow. The path filters are directory-based: a documentation change inside `server/**` or `worker/**` (for example `worker/README.md`) does trigger both image build checks. Pull-request builds validate both images but do not publish them. Normal CI still runs for pull requests and pushes to main.

The workflow targets `linux/amd64` and uses separate build contexts for the server and worker.

Required GitHub repository secrets:
- `DOCKER_USERNAME`
- `DOCKER_PASSWORD` — Docker Hub access token with push permission.

## Tags

For a push to the default branch, Docker metadata publishes:
- `latest`
- `main`
- `sha-<short-commit>`

Pull-request builds use a PR tag for build validation and do not push the image. Manual workflow dispatch also builds and publishes the default-branch image tags.

For repeatable deployment, prefer the commit-specific tag. The server and worker should normally be deployed from the same repository commit.

## Publishing is not deployment

A successful image build confirms that the image can be built and, on a main push, published. It does not update a running container or certify the live service. Follow [Deployment](deployment.md) to pull and recreate the server and worker separately.

The public website lives under `website/` and is deployed as static files to the Pages directory served by Caddy. Changes to it do not create a third Docker image or Compose service. See [Public website](public-site.md).
