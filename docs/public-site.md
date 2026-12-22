# Public website

The Playframe marketing website is a standalone static site in `website/`. It is served by the `playframe-site` image and Compose service. It does not share the Studio authentication cookie, API routes, SQLite database, media mounts, or archive.

## Service routing

- Public marketing website: host loopback `127.0.0.1:8101`.
- Private Studio/API: host loopback `127.0.0.1:8100`.

Configure Caddy with two distinct hostnames. Example:

```caddyfile
playframe.ikoyski.top {
    reverse_proxy 127.0.0.1:8101
}

# Keep the existing private Studio host and route unchanged for this release:
# util.pve.ikoyski.top:9449 {
#     reverse_proxy 127.0.0.1:8100
# }
```

The Studio call-to-action on the public site currently points to the existing authenticated Studio URL. Update that link when a dedicated Studio hostname is ready.

The website is built into the public-site Docker image by GitHub Actions. After the image is published, `docker compose pull playframe-site` and `docker compose up -d playframe-site` refresh it independently from Studio.
