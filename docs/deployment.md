# Playframe deployment configuration

Playframe has two independently deployed Compose services. Each deployment owns its Compose file, environment example, and private runtime environment file.

```text
server/
  docker-compose.yaml
  .env.example
  .env                 # local only; never commit

worker/
  docker-compose.yaml
  .env.example
  .env                 # local only; never commit
```

The Compose files and `.env.example` files are tracked in Git. The actual `.env` files contain host-specific paths, tokens, passwords, and provider credentials and must remain untracked.

## Initial configuration

Create each deployment's private environment file from its example and replace all placeholders:

```bash
cp server/.env.example server/.env
cp worker/.env.example worker/.env
```

The value of `PLAYFRAME_WORKER_TOKEN` must be identical in `server/.env` and `worker/.env`. Use a long random value. Keep all other secrets in the environment file for the service that needs them; in particular, keep the OpenRouter key and Studio session credentials on the server only.

The worker environment file must contain absolute Linux/WSL paths for the shared raw, music and output directories and its local SSD scratch directory. Confirm that the shared-storage mount is available before starting the worker. Do not change the normal raw mount from read-only. The Compose configuration mounts it a second time read-write solely for the explicit failed-job Delete operation.

The worker's default local inference configuration points to the existing laptop Ollama service:
- Stage 3 POV: `openbmb/minicpm-v4.7:1b`
- OCR enrichment: `glm-ocr:q8_0`

These values can be overridden in `worker/.env` when the installed tags or local endpoint differ. Ollama runs on the host; the worker container does not require GPU device passthrough.

## Validate configuration

Run from the repository root. These commands only validate Compose interpolation and syntax; they do not start or change containers:

```bash
docker compose --env-file server/.env -f server/docker-compose.yaml config -q
docker compose --env-file worker/.env -f worker/docker-compose.yaml config -q
```

## Deploy the Studio server

Run only on the explicitly selected Studio host after its placement, persistent storage, ingress and backup/restore plan have been approved:

```bash
docker compose --env-file server/.env -f server/docker-compose.yaml pull
docker compose --env-file server/.env -f server/docker-compose.yaml up -d
docker compose --env-file server/.env -f server/docker-compose.yaml ps
```

The server binds its API to host loopback on port 8100 and stores its SQLite database in the named Docker volume `playframe_data`. Preserve that volume when updating or replacing the container. The render gate remains disabled by default.

## Deploy the laptop worker

Run from the repository root on the laptop after confirming the SMB mount and local Ollama endpoint are available:

```bash
docker compose --env-file worker/.env -f worker/docker-compose.yaml pull
docker compose --env-file worker/.env -f worker/docker-compose.yaml up -d
docker compose --env-file worker/.env -f worker/docker-compose.yaml ps
```

The worker:
- reads `/media/raw` read-only;
- reads `/media/music` read-only;
- writes temporary work only under the local SSD `/scratch`;
- writes verified exports to `/media/output`; and
- has a separate `/media/raw-delete` writable mount for an explicitly requested, validated failed-job deletion.

Do not remove or rename the existing scratch directory, shared media folders, worker database data, or other persistent files as part of a Compose update. This Compose service does not declare a named volume for these host paths; they remain on their host locations.

## Updates and rollback

Use the same environment-file and Compose-file paths for future `pull`, `up -d`, `ps`, and `logs` operations. For rollback, set `PLAYFRAME_IMAGE_TAG` in that deployment's private `.env` to a known-good commit-specific tag, validate with `config -q`, then pull and recreate only that service.

Never copy a private `.env` into Git or paste its contents into support logs. If sharing configuration output, redact tokens, password hashes, session secrets, OAuth credentials, webhook secrets and private host paths.
