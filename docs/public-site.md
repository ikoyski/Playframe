# Public website deployment

The Playframe public website is a static site in `website/`. Its HTML, CSS, JavaScript and local assets are served from the homelab Pages directory by Caddy. It is independent of Studio and the worker.

## Separation

The website:
- Has no Dockerfile, Compose service or published Docker image.
- Does not share Studio's authenticated session, API, SQLite database, raw/media mounts or Archive.
- Contains project information and links to the repository, privacy policy and terms.
- Is deployed separately from the Studio server and laptop worker.

The Studio API is a private, authenticated application behind its own HTTPS route. Do not make the Studio hostname the public marketing site's content root.

## Source and deployment

Website source lives in `website/`:
- `index.html`
- `privacy.html`
- `terms.html`
- `robots.txt`
- `assets/`

The website-only deployment process copies the contents of `website/` into the selected Pages directory on the homelab Pages host. Deploy only the website contents; preserve sibling static sites and their files. The Pages directory itself is host-local and is not part of the Playframe Docker volumes.

After deployment, verify the public pages and assets over HTTPS:
- Home page
- `privacy.html`
- `terms.html`
- `assets/playframe-mark.svg`

Changes under `website/` do not trigger the Docker image publishing workflow. They do not require recreating Studio or the worker.

## Content accuracy

The public site should distinguish:
- Local Stage 3 (worker-host Ollama) from Cloud Stage 3 (selected JPEG frames sent through the server to OpenRouter).
- Stage 5 Creative Direction (OpenRouter-only; candidate metadata only).
- Verified local exports from optional YouTube publishing.
- Static marketing pages from authenticated Studio.

Keep private host paths, credentials, share names and deployment-only details out of public website content.
