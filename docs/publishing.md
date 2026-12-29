# Publishing integrations

Playframe keeps platform delivery separate from the verified production export. A YouTube upload failure does not change a completed render or remove its Archive entry.

## YouTube Shorts

Playframe uploads the verified MP4 through the YouTube Data API resumable upload flow. There is no separate Shorts upload endpoint; YouTube classifies eligible square or vertical videos up to three minutes as Shorts. Playframe currently creates vertical 45- or 60-second exports.

Official references: [YouTube video uploads](https://developers.google.com/youtube/v3/guides/uploading_a_video) · [TikTok Content Posting API](https://developers.tiktok.com/doc/content-posting-api-get-started/) · [TikTok Content Sharing Guidelines](https://developers.tiktok.com/doc/content-sharing-guidelines/).

The YouTube integration supports:
- OAuth connection to one YouTube channel.
- Encrypted refresh-token storage on the Playframe server.
- Short-lived access tokens delivered only to the authenticated laptop worker when it claims an upload.
- Resumable upload sessions, persisted encrypted so interrupted uploads can resume.
- Upload processing checks after the video is transferred.
- Manual upload from Archive or optional automatic upload after final export verification.
- Private, unlisted, or public visibility. New installations default to private.

### Google Cloud setup

1. Create or select a Google Cloud project and enable **YouTube Data API v3**.
2. Configure the OAuth consent screen. For initial testing, add your Google account as a test user.
3. Create an OAuth client of type **Web application**.

**Important for reliable operation:** Google documents that authorizations for an External OAuth app in **Testing** status expire after seven days, including refresh tokens issued for offline access. Testing is suitable for a short smoke test only. Before relying on automatic uploads, move the consent app to **Production** and complete any verification Google requires for the requested YouTube scopes. See [Google's app audience and publishing status guidance](https://support.google.com/cloud/answer/15549945).
4. Set the authorized redirect URI using the public HTTPS base URL selected for your Playframe Studio deployment:

   `https://<studio-public-host>/api/integrations/youtube/callback`

   Replace `<studio-public-host>` with the actual Studio hostname. The URI registered in Google Cloud must exactly match `PLAYFRAME_YOUTUBE_REDIRECT_URI` below.

5. Add the following variables to the private environment/configuration used by the selected Playframe Studio server deployment. Do not commit them to Git. The Studio deployment target is not fixed by this repository; do not assume a particular homelab LXC or host:

   - `PLAYFRAME_YOUTUBE_CLIENT_ID`
   - `PLAYFRAME_YOUTUBE_CLIENT_SECRET`
   - `PLAYFRAME_YOUTUBE_REDIRECT_URI` — must exactly match the authorized redirect URI above.
   - `PLAYFRAME_OAUTH_ENCRYPTION_KEY` — a Fernet key used to encrypt refresh tokens and resumable session URLs at rest.

Generate an encryption key once on a trusted machine with the server's Python cryptography package:

```bash
python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Store that value securely in the private server environment file. Keep the same key across container recreation and database restores. If the key is lost or changed, stored publishing credentials and session URLs cannot be decrypted; reconnect the channel. Never put the key in the repository, dashboard, or worker environment.

After deploying the server with these variables, open Studio → Settings → **Connect YouTube** and authorize the channel. You can then upload an existing completed export from Archive. To automate future uploads, enable **Automatically upload verified exports to YouTube Shorts** and save the settings.

The default visibility is **Private**. Change it to Unlisted or Public only when that matches your publishing intent. Automatic uploads are not enabled by default.

### Upload lifecycle

Each export has an independent YouTube publish request:
- **Queued** — waiting for the laptop worker.
- **Uploading** — the worker is transferring the verified MP4.
- **Processing** — YouTube has received the file and is processing it.
- **Completed** — YouTube reports processing succeeded; the video link is shown in Archive.
- **Failed** — the platform rejected or could not process the upload. The export remains in Archive and can be retried.

The worker verifies the output file size and SHA-256 against the final render manifest before uploading. The server holds the OAuth refresh token; the worker receives only a short-lived access token when it claims a task. The worker reads the MP4 from its existing shared output mount, so the server does not need a second copy of the large media file.

## TikTok

The intended integration is **Upload as Draft**: Playframe sends the finished file to the creator's TikTok inbox, and the user completes editing and posting in TikTok. It is not an automatic public post.

This integration is not enabled in the current YouTube publishing milestone. TikTok requires the Content Posting API product and approval for the `video.upload` scope. Its current App Review Guidelines say apps must not be for private or personal use, and its Content Sharing Guidelines explicitly reject a utility whose purpose is to upload to accounts managed by the developer or team. Because the current Playframe installation is self-hosted, eligibility is a real blocker until TikTok confirms that a broader, genuine creator-facing distribution model qualifies. App approval and account authorization must be confirmed before enabling the connector.

TikTok's content-sharing guidelines also prohibit adding a brand name, logo, watermark, link, or promotional branding to the content shared through its APIs. Playframe's current master export contains a PLAYFRAME watermark. A separate watermark-free TikTok export variant is therefore required before TikTok draft delivery can be activated.

The five-pending-drafts-per-user limit and TikTok's upload chunk constraints must also be respected by the future worker uploader. Until the app and clean export path are approved, use TikTok's own upload flow manually from the final export in Archive.
