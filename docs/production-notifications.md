# Jarvis production notifications

Playframe can send optional status events to Jarvis Command after an autonomous preparation failure or a render completion/failure. Notifications are a separate delivery path; they do not control job state or block export completion.

## Configure the connection

Generate a dedicated shared secret:

~~~bash
openssl rand -hex 32
~~~

Configure the matching values in both applications:

- Jarvis: `PLAYFRAME_WEBHOOK_SECRET`
- Playframe server: `JARVIS_WEBHOOK_SECRET`
- Playframe server: `JARVIS_WEBHOOK_URL` ending in `/api/playframe/events`

Use the Jarvis browser/API endpoint, not a Grafana endpoint. Do not reuse another integration's secret. Keep both settings in private runtime configuration.

Recreate the affected services after changing environment variables. Studio reports the integration configured only when both the URL and secret are present.

## Delivery and data

Playframe writes notifications to a SQLite outbox before attempting delivery. Failed deliveries are retried with exponential backoff, capped at 15 minutes, for up to 12 attempts. A notification that exhausts retries remains failed in the outbox and does not undo a render or change a verified export's status.

Example event IDs:
- `playframe:<job-id>:<render-id>:completed`
- `playframe:<job-id>:<render-id>:failed`
- `playframe:<job-id>:autonomous-failed:<attempt>`

The event payload contains status and brief text, job/render identifiers and optional relative output metadata. It does not include raw recordings, source audio, music files or rendered video contents.

Jarvis authenticates the request with the dedicated bearer secret and deduplicates event IDs for a bounded period in its event receiver. Actual audio playback also depends on Jarvis notification/audio settings.

## Verification

1. Confirm Studio Settings reports Jarvis notifications as configured.
2. Confirm the Jarvis event receiver is reachable from Studio.
3. Complete a controlled render and verify that the completion event appears in Jarvis.
4. Test a failure path only in a safe test environment.
5. Temporarily make the receiver unavailable, generate a test event, restore it and verify the outbox retries.

The final render gate is controlled separately by `PLAYFRAME_RENDERING_ENABLED`.
