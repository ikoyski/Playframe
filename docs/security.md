# Dashboard security

SavageEditor protects its browser dashboard with the same application-level shared-password model used by Jarvis Command. This is separate from Caddy Basic Auth.

## Required deployment settings

- \`SAVAGE_APP_PASSWORD_HASH\`: SHA-256 hexadecimal digest of the shared dashboard password.
- \`SAVAGE_SESSION_SECRET\`: stable random secret with at least 32 characters, used to sign browser sessions.
- \`SAVAGE_COOKIE_SECURE\`: leave \`true\` when using HTTPS through Caddy. Set it to \`false\` only for local HTTP development.

Generate the password hash without putting the plain password in shell history:

\`\`\`bash
python3 - <<'PY'
import getpass
import hashlib
password = getpass.getpass("SavageEditor dashboard password: ")
print(hashlib.sha256(password.encode("utf-8")).hexdigest())
PY
\`\`\`

Generate a separate session-signing secret:

\`\`\`bash
python3 -c 'import secrets; print(secrets.token_hex(32))'
\`\`\`

Put the resulting hash and session secret in the private \`.env\` file. Do not commit either value or paste the plain dashboard password into Compose files.

## Session behavior

- Successful login issues an HMAC-SHA256-signed, HttpOnly, SameSite=Lax cookie.
- Sessions expire after 12 hours and are held in server memory. Restarting the server invalidates existing browser sessions.
- Five failed attempts from a client within a 15-minute window trigger a 15-minute cooldown.
- Browser state-changing requests are checked against their Origin header when one is supplied.
- The login page and authenticated dashboard responses are marked no-store.

## Separate machine authentication

The Ryzen laptop does not use the browser password or session cookie. Its API calls continue to use \`Authorization: Bearer <SAVAGE_WORKER_TOKEN>\` on the worker-only endpoints:

- \`POST /api/workers/heartbeat\`
- \`POST /api/jobs\`

Those endpoints bypass browser-session checks only so the worker can authenticate with its own Bearer token. They are not anonymous. \`GET /api/health\` remains public for Docker health checks and basic uptime monitoring. All dashboard data and settings endpoints require a valid browser session.

## Trust boundary

Keep the application bound to host loopback and expose it through the trusted HTTPS Caddy route. The shared-password gate is suitable for a private homelab dashboard; it is not a multi-user identity, role, or fine-grained authorization system.
