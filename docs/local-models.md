# Laptop inference models

This document describes the local inference path available to the Playframe worker on SAM-LAPTOP. Ollama runs on the laptop's WSL2 host; the Docker worker calls it over HTTP and does not require GPU device passthrough.

## Stage 3 provider choices

Stage 3 Gameplay Vision & POV Evaluation is independently selectable in Studio Settings:

| Provider | Model | Where inference runs | Frame privacy |
|---|---|---|---|
| Local (default) | `qwen3-vl:4b` | SAM-LAPTOP Ollama | Frames stay on the laptop |
| Cloud | `deepseek/deepseek-v4.1-flash-1214` by default | OpenRouter, called by UTIL-PVE server | Only selected JPEG frames are sent to the server and OpenRouter |

The Local model tag is the target for the new provider option. It must be installed and configured before selecting Local:

```bash
ollama pull qwen3-vl:4b
```

Set this in the private worker runtime environment:

```dotenv
PLAYFRAME_POV_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_POV_VISION_MODEL=qwen3-vl:4b
```

An existing `PLAYFRAME_POV_VISION_MODEL` value such as `qwen3-vl:2b-instruct` overrides the code default. Change that private value to `qwen3-vl:4b` or remove it before using the new local default. Verify the exact installed tag with `ollama list`.

## Local GLM-OCR

GLM-OCR remains a separate local enrichment step in both Stage 3 provider modes. It reads the peak-near frame for candidates already discovered by Tesseract/audio. It does not create candidates, classify combat, attribute kills or qualify a candidate.

Private worker runtime configuration:

```dotenv
PLAYFRAME_OCR_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_OCR_VISION_MODEL=glm-ocr:q8_0
PLAYFRAME_OCR_VISION_MAX_CANDIDATES=12
PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS=60
```

Tesseract remains the broad low-cost discovery pass across sampled frames. GLM-OCR supplements it; it does not replace Tesseract or scan every frame.

## Stage 3 local POV responsibilities

Qwen3-VL 4B reviews chronological sampled frames and returns the structured POV classification, score evidence, visible contribution and kill/assist attribution fields. Its output is passed through the same deterministic server/worker qualification rules used for Cloud mode.

The model is not a calibrated probability. It must not infer player participation from a global kill banner, kill feed, minimap or teammate-only event. Ambiguous evidence remains unverified.

## Scheduling and GPU memory

The worker runs GLM-OCR enrichment first and POV vision second. They are sequential, not concurrent, to reduce simultaneous model pressure on the RTX 2050 4 GB GPU.

Ollama manages model residency and may unload or offload model layers based on available VRAM and system memory. A 4B model can require CPU offload on this GPU. Confirm the actual placement and memory usage during a real run:

```bash
ollama list
ollama ps
/usr/lib/wsl/lib/nvidia-smi
```

Historical tests on 2026-12-30 showed GLM-OCR Q8 and MiniCPM-V 4.7 1B resident together at 100% GPU, with their runtime allocations below their on-disk sizes. That test does not establish that Qwen3-VL 4B will fit entirely in VRAM or that concurrent operation is desirable.

## Cloud mode and data flow

Cloud Stage 3 does not send the source MP4 to OpenRouter. The worker still performs FFmpeg/FFprobe, Tesseract, local GLM-OCR, scene/audio discovery, candidate generation and JPEG frame extraction. It sends only shortlisted JPEGs to the server's worker-authenticated vision endpoint. UTIL-PVE uses its private `OPENROUTER_API_KEY` and the `OPENROUTER_VISION_MODEL` setting (default `deepseek/deepseek-v4.1-flash-1214`) to call OpenRouter.

POV evaluation is batched into one request for at most four candidates and up to three frames per candidate. If OCR cannot identify the game and automatic detection needs visual fallback, Cloud mode may make one additional game-detection request. Token usage is recorded in the analysis report and server logs. Successful structured results are cached for 30 days (up to 2,000 entries) by model, operation, prompt and sampled-frame content; the cache stores no screenshots and avoids repeat OpenRouter charges for identical reprocessing. The key is never sent to SAM-LAPTOP, and frames are not stored in the server data volume.

See [Stage 3 vision providers](stage3-vision-providers.md) for provider selection, security checks, API limits and full data flow.

## Stage 5 remains OpenRouter-only

Creative Direction still runs on UTIL-PVE using `OPENROUTER_MODEL`. It receives qualified candidate metadata and evidence, not gameplay frames. This provider-selection feature does not add a Local option to Stage 5.
