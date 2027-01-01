# Deployment and operations

Playframe runs as two separate Docker Compose projects: Studio on a self-hosted Linux host and the worker on a separate laptop or Linux machine. The public website is a third, independent static deployment; it is not a Compose service.

## Repository layout

~~~text
server/
  docker-compose.yaml
  .env.example
  .env                 # private, untracked

worker/
  docker-compose.yaml
  .env.example
  .env                 # private, untracked
~~~

Compose manifests and examples are tracked. Private `.env` files contain secrets, deployment URLs and host-specific paths. Never commit them or paste their contents into an issue or chat.

## Responsibilities and mounts

### Studio server

The server Compose service is named `playframe-server`. It binds the container's port 8000 to host loopback `127.0.0.1:8100`. Expose it to the browser and worker through the intended HTTPS reverse proxy; do not publish the application port directly to the internet.

The SQLite database is `/data/playframe.db` in the named Docker volume `playframe_data`. This volume is persistent application state. Preserve it when pulling images, recreating containers or changing Compose configuration. The server does not mount the raw, music or output shares.

### Laptop worker

The worker service and Compose project are named `playframe-worker`. The worker initiates outbound requests to the Studio API. It does not require an inbound laptop port.

| Host folder | Container mount | Access |
|---|---|---|
| Raw gameplay folder | `/media/raw` | Read-only normal intake |
| Same raw folder | `/media/raw-delete` | Read-write only for explicit failed-job Delete |
| Music library | `/media/music` | Read-only |
| Local SSD scratch | `/scratch` | Read-write |
| Shared output folder | `/media/output` | Read-write |

The worker refuses to claim final rendering unless `/media/output` is a mounted, writable directory. This prevents successful-looking output from being written into disposable container storage.

## Initial setup

Clone the repository on the server and worker machines. Create the private environment files once:

~~~bash
cp server/.env.example server/.env
cp worker/.env.example worker/.env
~~~

Edit the files locally and replace every placeholder.

The following values must match exactly in both files:
- `PLAYFRAME_WORKER_TOKEN`

Keep these values on the server only:
- `PLAYFRAME_APP_PASSWORD_HASH`
- `PLAYFRAME_SESSION_SECRET`
- `OPENROUTER_API_KEY`
- YouTube client secret and `PLAYFRAME_OAUTH_ENCRYPTION_KEY`
- `JARVIS_WEBHOOK_SECRET`

The worker file needs:
- `PLAYFRAME_API_URL`: the HTTPS Studio origin, without a path suffix.
- Absolute Linux/WSL paths for `PLAYFRAME_RAW_HOST_DIR`, `PLAYFRAME_MUSIC_HOST_DIR`, `PLAYFRAME_OUTPUT_HOST_DIR` and `PLAYFRAME_SCRATCH_HOST_DIR`.
- The worker's stable name.
- The Ollama endpoint and model tags if they differ from the examples.

Do not assume the WSL shared-storage mount exists simply because the drive is visible in Windows. Confirm it is mounted and readable before starting the worker.

## Validate both Compose files

Run from the repository root on the relevant machine:

~~~bash
docker compose --env-file server/.env -f server/docker-compose.yaml config -q
docker compose --env-file worker/.env -f worker/docker-compose.yaml config -q
~~~

These commands validate interpolation and syntax; they do not start containers.

## Deploy or update Studio

Run on the Studio host:

~~~bash
cd ~/Playframe
git pull --ff-only origin main

docker compose --project-name playframe   --env-file server/.env   -f server/docker-compose.yaml config -q

docker compose --project-name playframe   --env-file server/.env   -f server/docker-compose.yaml pull playframe-server

docker compose --project-name playframe   --env-file server/.env   -f server/docker-compose.yaml up -d --no-deps playframe-server

docker compose --project-name playframe   --env-file server/.env   -f server/docker-compose.yaml ps

curl -fsS http://127.0.0.1:8100/api/health
~~~

For a service-only update, `pull` and `up -d --no-deps` avoid recreating unrelated services. The server health endpoint should return a healthy JSON response.

## Deploy or update the worker

Run in WSL2 or Linux on the worker machine:

~~~bash
cd ~/playframe
git pull --ff-only origin main

docker compose --project-name playframe-worker   --env-file worker/.env   -f worker/docker-compose.yaml config -q

docker compose --project-name playframe-worker   --env-file worker/.env   -f worker/docker-compose.yaml pull playframe-worker

docker compose --project-name playframe-worker   --env-file worker/.env   -f worker/docker-compose.yaml up -d --no-deps playframe-worker

docker compose --project-name playframe-worker   --env-file worker/.env   -f worker/docker-compose.yaml ps

docker logs --since 5m playframe-worker
~~~

Check that the worker logs show its expected raw directory and that the Studio dashboard reports the worker online. For local Stage 3, confirm Ollama is reachable from inside the worker container and that the configured model tags are installed on the host.

## Image tags and paired releases

GitHub Actions publishes:
- `ikoyski/playframe-server`
- `ikoyski/playframe-worker`

The default branch publishes `latest`, `main` and a commit-specific `sha-<short-commit>` tag. Both deployments default to `PLAYFRAME_IMAGE_TAG=latest`. For a controlled rollout or rollback, set the same known-good commit-specific tag in both private environment files, validate Compose and pull/recreate the relevant service.

Do not assume that Git merge alone updates a running container. The image must be published and each service must be pulled/recreated.

## Operational checks

Useful read-only checks:

~~~bash
# Server health
curl -fsS http://127.0.0.1:8100/api/health

# Server logs
docker logs --since 15m playframe-server

# Worker logs
docker logs --since 15m playframe-worker

# Compose state (run with the correct project/file/env options)
docker compose --env-file server/.env -f server/docker-compose.yaml ps
docker compose --project-name playframe-worker --env-file worker/.env -f worker/docker-compose.yaml ps

# Local Ollama inventory on the worker host
ollama list
ollama ps
~~~

For a failed recording, inspect the worker log first, then the saved analysis report in Studio. Distinguish intake/staging failure, analysis/POV qualification failure, Creative Director plan validation failure, render failure and platform-publishing failure. A successful Stage 3 request does not by itself mean an export was produced.

## Persistence and safety

- Back up the Studio `playframe_data` volume and test restoration before upgrades that change database schema or before moving the server.
- Preserve the existing worker scratch root while work is active; staged copies are machine-local and lease-bound to that worker.
- Preserve the shared raw, music and output folders.
- Do not use `docker compose down -v`, `docker volume prune`, `docker system prune` or broad filesystem cleanup as part of a routine update.
- Never change the normal `/media/raw:ro` mount to read-write. The separate `/media/raw-delete:rw` mount is only for the explicit Delete workflow.
- Keep Ollama private to the worker host/network. Do not expose port 11434 publicly.
- Keep the server render safety gate off until the intended production workflow has passed acceptance checks. Enabling it does not change the production mode; it only permits queued approved renders to run.
