# Local inference models

This guide describes the local inference path for the Playframe worker. Ollama runs on the worker host (currently a Windows laptop using WSL2); the Docker worker reaches it over HTTP through `host.docker.internal`. The worker container does not need direct GPU-device passthrough.

## Models and responsibilities

| Model | Stage | Responsibility | Runs where |
|---|---|---|---|
| `glm-ocr:q8_0` | OCR enrichment | Reads one peak-near frame from selected candidates already discovered by Tesseract/audio | Local Ollama |
| `openbmb/minicpm-v4.7:1b` | Stage 3 | POV classification, evidence scoring, kill/assist attribution and visual game-identification fallback | Local Ollama when Stage 3 is Local |
| Configured OpenRouter vision model | Stage 3 Cloud | Same POV task through the server proxy when Cloud is selected | OpenRouter, called by Studio server |
| Configured `OPENROUTER_MODEL` | Stage 5 | Creative edit plan from compact candidate metadata | OpenRouter, called by Studio server |

GLM-OCR and POV vision run sequentially: GLM-OCR enrichment first, Stage 3 POV vision second. They are not launched concurrently. This reduces memory pressure on a laptop GPU with limited VRAM.

## Install and inspect the local models

Run on the laptop host, not inside the worker container:

~~~bash
ollama pull openbmb/minicpm-v4.7:1b
ollama pull glm-ocr:q8_0

ollama list
ollama ps
~~~

The model names are tags. Use the exact installed tag in the worker's private `worker/.env`.

To inspect NVIDIA placement in WSL2, use the WSL-provided utility if installed:

~~~bash
/usr/lib/wsl/lib/nvidia-smi
~~~

Ollama controls model loading and layer placement. A model may be partially offloaded or unloaded depending on available VRAM, context size and other resident processes. A prior `ollama ps` result is not a guarantee of placement on the next run; inspect during real analysis.

## Worker configuration

The Compose service passes these variables to the worker:

~~~dotenv
PLAYFRAME_POV_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_POV_VISION_MODEL=openbmb/minicpm-v4.7:1b
PLAYFRAME_POV_MAX_CANDIDATES=12
PLAYFRAME_POV_VISION_TIMEOUT_SECONDS=60
PLAYFRAME_POV_VISION_MAX_TOKENS=1024

PLAYFRAME_OCR_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_OCR_VISION_MODEL=glm-ocr:q8_0
PLAYFRAME_OCR_VISION_MAX_CANDIDATES=12
PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS=60
~~~

The tracked worker Compose file provides these defaults and passes them to the container. Actual values in `worker/.env` override them. Do not place an OpenRouter API key in the worker environment.

### Local POV limits

- `PLAYFRAME_POV_MAX_CANDIDATES`: local evaluation limit, default 12, clamped to 1–30.
- `PLAYFRAME_POV_VISION_TIMEOUT_SECONDS`: local request timeout, default 120 seconds in code; clamped to 10–240 seconds. The example Compose configuration sets 60 seconds.
- `PLAYFRAME_POV_VISION_MAX_TOKENS`: default 1024; clamped to 256–4096.
- Up to five chronological sampled frames are sent to the local POV model per candidate.

### OCR enrichment limits

- `PLAYFRAME_OCR_VISION_MAX_CANDIDATES`: default 12, clamped to 1–30.
- `PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS`: default 60 seconds, clamped to 10–240 seconds.
- One peak-near frame is sent to GLM-OCR per selected candidate.
- If the OCR endpoint or model is not configured or fails, Tesseract discovery results are retained. GLM-OCR does not create candidates and does not qualify them.

## Privacy and provider selection

When Stage 3 is set to **Local**, sampled images used for game detection and POV evaluation are sent only to the configured local Ollama endpoint. They do not go through the Playframe server's OpenRouter proxy.

When Stage 3 is set to **Cloud**, GLM-OCR still runs locally, but selected POV/game-detection JPEG frames are sent from the worker to the authenticated `POST /api/worker/vision` endpoint. The Studio server uses its private `OPENROUTER_API_KEY` to call the configured `OPENROUTER_VISION_MODEL`. The key is never sent to the worker. The entire source recording is not uploaded.

Stage 5 Creative Direction is always OpenRouter-only, regardless of the Stage 3 provider. It receives compact candidate metadata and assessment summaries, not frames or source media.

See [Stage 3 vision providers](stage3-vision-providers.md) and [POV intelligence](pov-intelligence.md) for full data flow and qualification behavior.
