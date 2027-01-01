# Security and data handling

Playframe is self-hosted. The installation operator controls the network, hosts, storage, user access, backups and enabled external services.

## Browser authentication

The Studio dashboard uses a shared-password login gate:

- `PLAYFRAME_APP_PASSWORD_HASH` — 64-character hexadecimal SHA-256 digest of the password.
- `PLAYFRAME_SESSION_SECRET` — stable secret of at least 32 characters.
- `PLAYFRAME_COOKIE_SECURE` — use `true` behind HTTPS.

Generate a password hash without putting the plain password in shell history:

~~~bash
python3 - <<'PY'
import getpass
import hashlib
password = getpass.getpass("Playframe dashboard password: ")
print(hashlib.sha256(password.encode("utf-8")).hexdigest())
PY
~~~

Generate the session secret separately:

~~~bash
python3 -c 'import secrets; print(secrets.token_hex(32))'
~~~

The browser session cookie is HttpOnly, SameSite=Lax and HMAC-SHA256 signed. Sessions have a maximum age of 12 hours and are stored in server memory; restarting Studio invalidates active sessions. Five failed login attempts within a 15-minute window trigger a 15-minute cooldown. This is a single shared-password gate, not multi-user identity or role-based access control.

## Worker authentication

The worker uses `Authorization: Bearer <PLAYFRAME_WORKER_TOKEN>` on worker-only endpoints. This token is separate from the browser password and session cookie. Use a long random value, keep it in the two private environment files and never put it in source control, job reports or screenshots.

Browser endpoints require a valid Studio session. The liveness endpoint `GET /api/health` is public for monitoring. Worker endpoints use the bearer token and active job/worker lease checks.

## Network exposure

- Bind Studio to host loopback and expose it through the intended HTTPS reverse proxy.
- Do not expose the application container port directly to the internet.
- The worker connects outbound to the Studio HTTPS origin; no inbound laptop port is required.
- Keep Ollama reachable only on the trusted worker host/network. Do not expose port 11434 publicly.
- Do not publish the Studio SQLite volume or share mount over a public file-serving route.

## Provider and media boundaries

| Feature | Data leaving the worker |
|---|---|
| Local Stage 3 | No frames sent to a remote vision service |
| Cloud Stage 3 | Selected compressed JPEG frames are sent to Studio, then OpenRouter; the full source MP4 is not uploaded |
| Stage 5 | Compact candidate metadata and structured assessment/evidence summaries; no video, frames or audio |
| Source-cut previews | Short low-resolution MP4 review proxies uploaded to authenticated Studio |
| Music catalog | Metadata and short MP3 previews; full music source files remain on shared storage |
| YouTube upload | Verified final master MP4 transferred from the worker to YouTube |
| Jarvis notifications | Small event/status metadata, not media contents |

For Cloud Stage 3, the OpenRouter API key stays on Studio. Frames are handled in memory by the server and are not saved to the application data volume or logged as image contents. Successful structured responses are cached for 30 days, capped at 2,000 entries; the cache stores model output and usage metadata, not screenshots.

Stage 5 uses `OPENROUTER_API_KEY` on the server. If Local Stage 3 is selected, the worker's sampled frames remain within the local Ollama request path. The selected provider is stored per job at claim time, so changing the Studio setting does not switch a job already in progress.

## Raw and output storage

- The normal raw intake mount is read-only.
- The worker uses local SSD scratch for staging and intermediates.
- The shared output mount is required and verified before a render can be claimed.
- Studio's explicit Delete action is destructive: it queues a worker request that can unlink the exact raw source for an eligible failed job after size/mtime/path verification. The worker refuses to delete if the source identity changed. Do not describe this action as a non-destructive database-only delete.
- Protect the Studio `playframe_data` volume, source/output storage, worker scratch and backups with host-level access controls.

## Publishing secrets

YouTube refresh tokens and resumable upload session URLs are encrypted using the server's `PLAYFRAME_OAUTH_ENCRYPTION_KEY` (Fernet key). Keep this value stable and backed up securely alongside the database. If the key is lost or changed, stored credentials cannot be decrypted and the channel must be reconnected.

Jarvis uses its own shared webhook secret. OpenRouter credentials and all other provider credentials remain on the server, not on the worker.

## Operational hygiene

Keep `.env` files untracked, rotate credentials if exposed, back up persistent application data, test restores and review host/proxy logs for accidental secret disclosure. Redact tokens, passwords, hashes, OAuth credentials, webhook secrets, private paths and personal media details before sharing diagnostics.
