# Laptop inference models

This document records the local models used by the Playframe worker on SAM-LAPTOP. Models run through the laptop's existing Ollama service inside WSL2. The worker calls that service over HTTP; the Docker worker does not need direct GPU passthrough.

## Active Playframe models

| Role | Exact Ollama tag | Purpose | Observed runtime allocation | GPU placement |
|---|---|---|---:|---|
| UI OCR enrichment | `glm-ocr:q8_0` | Reads HUD text, kill announcements, scoreboard, timers and numeric UI from candidate peak frames | About 1.4 GB | 100% GPU |
| POV visual assessment | `openbmb/minicpm-v4.7:1b` | Reviews sampled candidate frames for player-controlled-hero activity, targets and local combat | About 682–760 MB | 100% GPU |

The Ollama library lists GLM-OCR Q8 at about 1.8 GB on disk. The locally installed MiniCPM-V 4.7 1B tag was listed at about 1.8 GB on disk. Runtime allocations reported by `ollama ps` are lower and are not equivalent to the downloaded model sizes.

### Responsibilities and trust boundaries

**GLM-OCR Q8**

- Performs a focused second-pass text recognition request on the sampled frame nearest each selected candidate's peak timestamp.
- Its extracted text is stored as `candidate.ocr_intelligence` and shown in the candidate review UI.
- It does not create candidates, classify combat, attribute kills, or qualify a candidate.
- It supplements the broad Tesseract pass; it does not currently replace Tesseract or scan every frame in the recording.

**MiniCPM-V 4.7 1B**

- Performs the existing POV assessment over up to five chronological sampled frames per candidate.
- Its result is stored as `candidate.pov_assessment`.
- Its classifications continue to control the existing conservative qualification and autonomous-planning gates.
- Model output is not a calibrated probability. Ambiguous evidence must remain in review.

The two requests are launched concurrently. Each evaluator works on its own candidate copies, and the worker merges their results after both complete. OCR output is evidence for human review and is not used to override MiniCPM's verdict or independently approve a highlight.

## Other models tested, not used by Playframe

| Model | Test result | Decision |
|---|---|---|
| `qwen3-vl:2b-instruct` | `ollama ps` reported 20% CPU / 80% GPU on the 4 GB RTX 2050 | Excluded because the laptop worker requires GPU-only inference |
| `cryptidbleh/gemma4-claude-opus-4.6:latest` | Text-only derivative; no image input | Not used for Playframe visual analysis; retained separately for text-oriented Jarvis use |

## GPU-only and concurrency validation

The following behavior was observed on SAM-LAPTOP on 2026-12-30:

- GLM-OCR Q8 and MiniCPM-V 4.7 1B appeared together in `ollama ps`.
- Both reported `100% GPU` when resident at the same time.
- Two separate `ollama run` requests were launched approximately 10 ms apart and both completed successfully.
- Their measured request intervals overlapped. During a synchronized run, GPU utilization samples reached 72% and then 83–85% while the requests were in progress.
- WSL's `/usr/lib/wsl/lib/nvidia-smi` reported 3,283 MiB used out of 4,096 MiB during that test.

This verifies simultaneous model residency and overlapping request handling in the tested CLI scenario. It is not a sustained-throughput benchmark and does not establish that both models execute GPU kernels at exactly the same instant in every scheduling interval. Recheck `ollama ps` and GPU memory/utilization after changes to model tags, context sizes, image resolution or Ollama runtime settings.

Useful WSL commands:

```bash
ollama list
ollama ps
/usr/lib/wsl/lib/nvidia-smi
```

Do not install a Linux NVIDIA driver into WSL just to obtain `nvidia-smi`; use the WSL-provided utility when present.

## Worker configuration

Keep these values in private worker runtime configuration, not in Git:

```dotenv
PLAYFRAME_POV_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_POV_VISION_MODEL=openbmb/minicpm-v4.7:1b
PLAYFRAME_POV_MAX_CANDIDATES=12
PLAYFRAME_POV_VISION_TIMEOUT_SECONDS=60

PLAYFRAME_OCR_VISION_URL=http://host.docker.internal:11434/api/generate
PLAYFRAME_OCR_VISION_MODEL=glm-ocr:q8_0
PLAYFRAME_OCR_VISION_MAX_CANDIDATES=12
PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS=60
```

Both URLs can point to the same trusted local Ollama `/api/generate` endpoint. If `PLAYFRAME_OCR_VISION_URL` is omitted, the OCR evaluator falls back to `PLAYFRAME_POV_VISION_URL`. The OCR model remains disabled unless `PLAYFRAME_OCR_VISION_MODEL` is explicitly set.

The endpoint shown above is an example only. Verify that the actual Docker worker can reach the laptop's Ollama endpoint before enabling these settings. Do not expose Ollama to the public internet. No secrets, private IPs or host-specific paths belong in this document or in the repository.

The worker starts the OCR and POV requests concurrently, but it does not manage, stop, unload or reconfigure Ollama. Ollama's own keep-alive and scheduling behavior controls model residency. The worker uses no CPU inference fallback by design; confirm the model reports `100% GPU` on the laptop before production processing.

## Current limits and calibration status

- The GLM-OCR enrichment pass only runs for candidates already discovered by Tesseract/audio. It cannot recover an event that the initial discovery stage missed.
- GLM-OCR reads one peak-near frame per candidate in this increment. It does not provide portrait-to-kill attribution or spatial UI layout.
- MiniCPM has shown weak unaided MLBB interpretation on the current Balmond/Claude/Hanabi screenshot. It must be calibrated against real footage; keep ambiguous results in human review.
- MLBB player-kill selection now requires a separately confirmed player_kill attribution, qualified direct-combat POV, at least 0.85 kill confidence, and strong player-action, enemy-interaction and visible-outcome component scores. Confirmed assists are a fallback only when no player kill is confirmed. Global announcements and teammate kills are excluded; the target duration is a ceiling, so short kill-only edits are allowed.
- The current implementation and settings have not been deployed to the laptop worker. The model tags were tested manually through WSL Ollama CLI; Docker-to-WSL endpoint connectivity and sustained multi-minute job throughput remain to be verified.
- Autonomous production must remain gated by the existing POV qualification checks and should not be enabled based solely on the model-residency test.
