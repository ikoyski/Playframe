# Stage 3 vision providers

Stage 3 is the gameplay-analysis vision stage. Its provider is selected independently in Studio Settings. Stage 5 Creative Direction remains OpenRouter-only and continues to use the existing `OPENROUTER_MODEL` configuration.

## Provider choices

| Setting | Execution | Model |
|---|---|---|
| Local (default) | Laptop worker calls its local Ollama service | `qwen3-vl:4b` |
| Cloud | Laptop worker sends selected JPEG frames to the authenticated server proxy; the server calls OpenRouter | `OPENROUTER_VISION_MODEL`, default `deepseek/deepseek-v4.1-flash-1214` |

The default Cloud model is selected for multi-provider availability: OpenRouter currently lists 43 providers for DeepSeek V4.1 Flash 1214 with automatic failover. The prior Qwen3.7 Flash default is currently listed with one provider, so it has no alternate provider to route to when that host returns a gateway error.

The persisted setting is `stage3_vision_provider`, with values `local` or `openrouter`. Existing databases receive the default `local` setting during initialization.

## What remains on the worker

The worker remains responsible for source-local processing in both modes:

- Reading the staged source from the laptop's scratch directory and verifying its SHA-256.
- FFmpeg/FFprobe media inspection and representative frame sampling.
- Tesseract discovery, local GLM-OCR enrichment, scene-change detection and audio activity.
- Candidate generation and local extraction of the selected JPEG frames.

The complete source recording is never uploaded for Stage 3 vision.

## Local mode

Install the model on SAM-LAPTOP through the existing Ollama service:

```bash
ollama pull qwen3-vl:4b
```

Set `PLAYFRAME_POV_VISION_MODEL=qwen3-vl:4b` in the private worker runtime environment. This setting overrides the code default, so an old `qwen3-vl:2b-instruct` value must be changed or removed before choosing Local in Studio.

Keep `PLAYFRAME_POV_VISION_URL` pointed at the Ollama `/api/generate` endpoint reachable from the worker container. Do not expose Ollama publicly. The worker does not need GPU passthrough: Ollama runs on the laptop host.

Local mode uses the existing deterministic POV normalizer and qualification policy. A missing model, endpoint failure or malformed result leaves the candidate unverified; it does not relax player-kill or assist evidence rules.

## Cloud mode

The worker calls the server's worker-authenticated `POST /api/worker/vision` endpoint while it holds the active job-analysis lease. The server verifies:

- The request has a valid worker bearer token.
- The job is currently in `analyzing` state and is leased to that worker.
- The requested job identifier and operation are valid.
- Every frame is base64-encoded JPEG, within the per-frame and total batch size limits.

The server uses its private `OPENROUTER_API_KEY` and `OPENROUTER_VISION_MODEL`. The API key is never sent to the laptop worker. Frames are passed to OpenRouter as in-memory data URLs; the server does not save them to the application volume or log image contents.

### Usage controls

- OCR/game-profile signatures are checked before asking a vision model to identify the game.
- A cloud game-detection request is made only when automatic OCR detection is inconclusive and visual fallback frames are available.
- POV assessment selects at most four candidates, using up to three chronological JPEG frames per candidate.
- The selected POV candidates are sent in one batched request, not one request per candidate.
- Candidates outside the limit remain unverified and are not automatically promoted.
- Token usage, model and actual provider request count are recorded in the analysis report; the server logs token counts without logging frames.
- The server caches successful structured vision results by model, operation, prompt and exact sampled-frame content for 30 days, capped at 2,000 entries. The cache stores model output and usage metadata only; it never stores screenshots. An exact reprocess cache hit makes no additional OpenRouter call.
- Provider failures do not silently fall back to Local. Unassessed candidates remain unverified.

The current cloud path can use up to two requests for one recording: one optional visual game-detection request and one POV batch request. If OCR identifies the game, the detection request is skipped.

## GPU and model scheduling

The worker runs GLM-OCR enrichment first and Stage 3 POV vision second. The two model stages are sequential to avoid launching concurrent vision-model requests against the laptop's 4 GB RTX 2050.

Ollama manages model residency. A 4B model may still require CPU offload depending on the laptop's available VRAM, context and other resident models. Confirm behavior with `ollama ps` and the WSL-provided `/usr/lib/wsl/lib/nvidia-smi` utility during a real analysis run.

## Stage 5 is unchanged

Creative Direction continues to execute on the server using the configured OpenRouter model and existing validation. It receives candidate evidence and metadata only; gameplay frames are not passed to Stage 5. There is no Local Stage 5 option in this change.
