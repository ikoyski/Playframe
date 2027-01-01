# Stage 3 vision providers

Stage 3 performs game-identification visual fallback and candidate POV evaluation. Its provider is selected independently in Studio Settings. Stage 5 Creative Direction remains OpenRouter-only.

## Provider choices

| Studio setting | Execution | Model |
|---|---|---|
| Local | Worker calls the laptop's local Ollama endpoint | `openbmb/minicpm-v4.7:1b` by default |
| Cloud | Worker sends selected JPEG frames to Studio's authenticated vision proxy; Studio calls OpenRouter | `OPENROUTER_VISION_MODEL`, default `deepseek/deepseek-v4.1-flash-1214` |

The persisted setting is `stage3_vision_provider`, with values `local` or `openrouter`. New installations default to `local`. The live value is stored in the Studio database and can differ from the code default.

## Work that remains local in both modes

The worker always:
- Reads the staged MP4 from its own scratch directory and verifies its source SHA-256.
- Uses FFmpeg/FFprobe for media inspection, sparse frame sampling and scene-change detection.
- Measures local audio activity.
- Runs Tesseract OCR over sampled frames.
- Runs GLM-OCR enrichment locally before POV evaluation.
- Generates candidate windows and extracts the selected compressed JPEGs.

The complete source recording is not uploaded for Stage 3 vision.

## Local mode

Install the model on the worker host through the existing Ollama service:

~~~bash
ollama pull openbmb/minicpm-v4.7:1b
ollama pull glm-ocr:q8_0
ollama list
~~~

Configure the worker's private environment file:

~~~dotenv
PLAYFRAME_POV_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_POV_VISION_MODEL=openbmb/minicpm-v4.7:1b
PLAYFRAME_OCR_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_OCR_VISION_MODEL=glm-ocr:q8_0
~~~

The Compose file supplies these defaults and maps `host.docker.internal` to the Docker host gateway. On WSL2, the Ollama endpoint must be reachable from inside the worker container. Do not publish Ollama's port to the internet.

Local POV evaluation defaults to 12 candidates and up to five chronological frames per candidate. The limit and request timeout are configurable through the worker environment. Candidates beyond the configured limit remain unverified; model failures do not silently qualify them.

## Cloud mode

When Cloud is selected, the worker sends a request to the authenticated server endpoint:

~~~http
POST /api/worker/vision
Authorization: Bearer <PLAYFRAME_WORKER_TOKEN>
~~~

The server checks the worker token, current job-analysis lease and request bounds. It validates JPEG encoding, image dimensions by encoded-size constraints, and the total payload limit. The server uses its private `OPENROUTER_API_KEY`; the key never reaches the worker.

Cloud POV evaluation:
- Evaluates at most four candidates by default; this can be configured from 1–4.
- Sends up to three chronological frames per selected candidate in one batched request.
- Leaves candidates outside the limit unverified.
- May make an additional visual game-detection request with up to five frames if OCR identity is inconclusive.
- Does not silently fall back to Local if OpenRouter fails.

The server sends frames to OpenRouter as in-memory image data. It does not save the screenshots to its application volume or log their contents. The source MP4 remains on the worker.

Successful structured results are cached for 30 days, capped at 2,000 entries. The cache key includes model, operation, prompt and exact sampled-frame contents. The cache stores the structured response, model and usage metadata, not screenshots. An exact match on reprocessing can therefore reuse a previous result without another provider call.

## Shared qualification rules

Local and Cloud pass model output through the same normalization and deterministic POV scoring/qualification logic. The classification thresholds, kill/assist attribution rules and autonomous evidence gate do not depend on provider selection. See [POV intelligence](pov-intelligence.md).

## Stage 5 is separate

Stage 5 always runs on Studio through `OPENROUTER_MODEL`. It receives compact candidate evidence, profile context and POV assessment summaries, never frames, images, full recordings or audio. Selecting Local for Stage 3 does not make Stage 5 local and does not remove the server's OpenRouter requirement.
