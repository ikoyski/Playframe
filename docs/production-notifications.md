# Jarvis production notifications

SavageEditor can send a notification to Jarvis when a render completes or fails, or when autonomous preparation stops safely.

## Configure the connection

Generate a dedicated shared secret:

```sh
openssl rand -hex 32
```

Configure the same value in both applications:

- Jarvis: `SAVAGE_EDITOR_WEBHOOK_SECRET`
- SavageEditor: `JARVIS_WEBHOOK_SECRET`

On the SavageEditor server, set `JARVIS_WEBHOOK_URL` to the Jarvis browser-facing URL ending in `/api/savage-editor/events`. Do not use Jarvis's Grafana endpoint or reuse `SENTINEL_WEBHOOK_SECRET`.

Recreate both applications after changing environment variables. The SavageEditor dashboard reports Jarvis as configured only when both the URL and secret are present.

## Delivery behavior

SavageEditor stores outbound events in a SQLite outbox before delivery. A background dispatcher retries failures with exponential backoff, capped at 15 minutes, for up to 12 attempts. Events that reach the retry limit remain marked failed in the outbox and do not affect render completion status.

Every event uses a stable ID, for example:

- `savageeditor:<job-id>:<render-id>:completed`
- `savageeditor:<job-id>:<render-id>:failed`
- `savageeditor:<job-id>:autonomous-failed:<attempt>`

Jarvis authenticates requests using the dedicated Bearer secret and deduplicates event IDs in memory for 24 hours. A duplicate accepted event receives HTTP 200. Jarvis then publishes a production event to its existing Console SSE channel. Connected Console clients display the event and use the existing Audio Alerts voice queue.

Audio Alerts must be enabled and unlocked separately in each browser. The Jarvis event bus is in memory and not replayed to a browser that was disconnected when the event was published.

SavageEditor sends only event metadata (status, short text, job/render IDs, and an optional relative output path). It does not send raw gameplay recordings, source audio, music files, or rendered video contents.

## Manual verification

1. Confirm the SavageEditor dashboard shows **Jarvis notifications — Configured**.
2. Enable and unlock Audio Alerts in the Jarvis browser.
3. Complete a controlled render. Jarvis should announce: “Your SavageEditor export is ready.”
4. Cause a controlled render failure in a test environment. Jarvis should announce that the export could not be completed.
5. Temporarily stop Jarvis or block the route, produce an event, then restore Jarvis. Confirm the outbox retries and marks the event delivered.
6. Confirm duplicate retries do not produce repeated Console notifications while Jarvis remains running.

Keep `SAVAGE_RENDERING_ENABLED=false` until the autonomous workflow has passed its dry-run checks and a controlled render is approved.
