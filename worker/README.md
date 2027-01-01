# Playframe Worker

The worker is the media-execution component of Playframe. It runs separately from Studio, scans the configured raw folder, stages each source on local SSD scratch, analyzes and edits from the staged copy, and writes verified exports to the shared output mount. It initiates all network requests to Studio.

For production Docker installation and update instructions, see [Deployment](../docs/deployment.md). For the server/worker protocol, see [Worker protocol](../docs/worker-protocol.md).

## Responsibilities

- Recursively scan supported raw video files after a stable size/mtime window.
- Register each unchanged source idempotently with Studio.
- Stage the source in job-specific local scratch and verify file size and SHA-256.
- Run FFprobe/FFmpeg inspection, Tesseract OCR, scene-change and audio-activity analysis.
- Resolve the game profile using OCR signatures and Stage 3 visual fallback.
- Run local GLM-OCR enrichment, then selected-provider Stage 3 POV evaluation sequentially.
- Create low-resolution source-cut review proxies from the verified scratch copy.
- Claim approved render work only when the shared output mount is mounted and writable.
- Render and verify a single 9:16 H.264 master MP4.
- Synchronize music metadata/previews and, when assigned, upload verified YouTube exports.
- Advance Autonomous planning when Studio's production mode is set to Autonomous.

## Container mounts

The supported production Compose configuration uses these mounts:

| Container path | Purpose | Access |
|---|---|---|
| `/media/raw` | Normal source intake | Read-only |
| `/media/raw-delete` | Explicit failed-job Delete action | Read-write |
| `/media/music` | User-supplied music and rights sidecars | Read-only |
| `/scratch` | Staged source, sampled frames, previews and intermediates | Read-write local SSD |
| `/media/output` | Verified master exports and temporary promotion folders | Read-write shared storage |

Do not merge the two raw mounts. Normal intake and editing use the read-only mount. The separate writable mount is used only by an explicit Delete request after the worker rechecks the source path, file size and modification timestamp. That operation can delete the exact original raw recording associated with the failed job.

## Local model configuration

The worker calls Ollama on its host through the Docker host gateway:
- POV/game visual model: `openbmb/minicpm-v4.7:1b`
- OCR enrichment: `glm-ocr:q8_0`

GLM-OCR runs first and POV evaluation second. They are sequential. The worker container does not need a GPU device passed through because Ollama performs inference on the laptop host.

Stage 3 may instead be set to Cloud in Studio Settings. In Cloud mode the worker sends selected JPEG frames to the authenticated Studio proxy, and Studio uses its private OpenRouter key. Stage 5 Creative Direction remains OpenRouter-only in either mode.

## Common environment variables

The tracked `worker/.env.example` documents the complete Compose configuration. Common settings include:

| Variable | Purpose |
|---|---|
| `PLAYFRAME_API_URL` | HTTPS Studio origin |
| `PLAYFRAME_WORKER_TOKEN` | Shared bearer token; must match server |
| `PLAYFRAME_WORKER_NAME` | Stable worker display/identity name |
| `PLAYFRAME_RAW_HOST_DIR` | Host path mounted read-only and separately for Delete |
| `PLAYFRAME_MUSIC_HOST_DIR` | Host path to music source folder |
| `PLAYFRAME_OUTPUT_HOST_DIR` | Host path to output folder |
| `PLAYFRAME_SCRATCH_HOST_DIR` | Local SSD scratch directory |
| `PLAYFRAME_POV_VISION_URL` / `MODEL` | Local Ollama POV endpoint and model |
| `PLAYFRAME_OCR_VISION_URL` / `MODEL` | Local Ollama OCR endpoint and model |

Keep the actual values in the private `worker/.env` file. Do not commit tokens or host paths.

## Logs and diagnosis

~~~bash
docker logs --since 15m playframe-worker
ollama list
ollama ps
~~~

The first log lines should identify the worker and raw directory. An analysis log should show whether Stage 3 used `provider=local` or `provider=openrouter`. Use the saved analysis report to distinguish game-profile detection, candidate discovery, POV qualification and Creative Director planning failures.

Do not re-upload a source simply because a processing attempt failed. Use Studio's supported Reprocess action when the source is still present and its identity can be verified. See the dashboard and [Worker protocol](../docs/worker-protocol.md) for the distinction between failed processing, failed autonomous planning and failed rendering.
