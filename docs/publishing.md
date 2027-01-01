# Publishing integrations

Publishing is separate from production rendering. A completed render is a verified master export; a YouTube upload has its own queued, transferring, processing and completed/failed state. A publishing failure does not invalidate or remove the verified export.

## YouTube Shorts

Playframe supports one connected YouTube channel through the YouTube Data API resumable upload flow. YouTube determines whether an uploaded square/vertical video qualifies as a Short; Playframe creates a vertical 45- or 60-second master.

Implemented behavior:
- Connect one channel through Studio Settings using Google OAuth.
- Store the refresh token encrypted in the Studio database using the server's Fernet encryption key.
- Claim uploads on the laptop worker; the server provides a short-lived access token for the claimed task.
- Read the verified MP4 from the worker's shared output mount.
- Verify the file size and SHA-256 against the completed render manifest before upload.
- Persist resumable upload session information so interrupted transfers can resume.
- Poll YouTube processing status and show the result in Archive.
- Upload manually from Archive or enable optional automatic upload after final export verification.

New installations default to Private visibility. Studio also supports Unlisted and Public. Automatic upload is disabled by default.

## Google Cloud and OAuth setup

1. Create or select a Google Cloud project and enable YouTube Data API v3.
2. Configure the OAuth consent screen and add test users when using Testing status.
3. Create a Web application OAuth client.
4. Register the exact redirect URL for the Studio deployment:
   `https://<studio-public-host>/api/integrations/youtube/callback`
5. Configure these variables in the private server environment:
   - `PLAYFRAME_YOUTUBE_CLIENT_ID`
   - `PLAYFRAME_YOUTUBE_CLIENT_SECRET`
   - `PLAYFRAME_YOUTUBE_REDIRECT_URI` — must match the registered redirect URL exactly.
   - `PLAYFRAME_OAUTH_ENCRYPTION_KEY` — Fernet key used to encrypt refresh tokens and resumable session URLs.

Generate a Fernet key on a trusted machine with the server's Python dependency:

~~~bash
python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
~~~

Keep the key stable across container updates and database restores. Back it up securely with the Studio database. Do not put it in the worker environment or repository.

Google OAuth Testing-mode expiry and verification requirements can change. Check Google's current audience/publishing guidance before using a Testing consent screen for long-running uploads.

After deploying the server variables, use Studio Settings → **Connect YouTube** to authorize the channel. Verify the account appears connected before queuing an upload.

## Upload lifecycle

| State | Meaning |
|---|---|
| Queued | Waiting for the worker |
| Uploading | Worker is transferring the verified MP4 |
| Processing | YouTube received the upload and is processing it |
| Completed | YouTube reports successful processing; Archive shows the link |
| Failed | Transfer or platform processing failed; the export remains available for retry |

The worker reads the master from the shared output mount. The server does not need a second copy of the large MP4. If the connected channel is disconnected, active queued/transferring/processing requests are marked failed and must be reconnected/retried as appropriate.

## TikTok

TikTok draft upload is not implemented in the current application. Do not treat the `tiktok` output target or music-platform eligibility value as proof that Playframe can upload to TikTok. The current renderer creates one master MP4; platform-specific transcodes and a dedicated watermark-free TikTok export variant are not implemented.

A future TikTok integration would require a supported app/API configuration, the appropriate app review and scope, a creator-facing authorization flow, platform-specific compliance and an output variant that satisfies the platform's content rules. Until that is implemented, creators can upload the verified export manually using TikTok's own workflow.
