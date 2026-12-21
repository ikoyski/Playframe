# SavageEditor worker

The worker runs on the Ryzen laptop, initiates outbound requests to the SavageEditor control plane, and reads a locally mounted SMB raw folder. Do not point it at a UNC path inside the server container; the worker must see the shared-pve mount from the laptop.

## Current behavior

- Recursively scans the configured raw folder for supported video files.
- Waits until file size and modification time remain unchanged for the configured stability window.
- Validates media readability with FFprobe and registers jobs idempotently.
- Sends worker heartbeats and reports capabilities.
- Claims one queued job at a time using a server-side expiring lease.
- Copies the source to local SSD scratch without modifying the raw original.
- Verifies source stability, byte count, and SHA-256 of the scratch copy.
- Reports `staged` only after checksum verification.
- Claims the staged job again on the same worker, then runs local gameplay analysis.
- Uses FFmpeg/FFprobe for sparse frame sampling, scene changes and media metadata.
- Uses Tesseract OCR to detect MLBB announcements such as Savage, Maniac, Legendary, multi-kills and match-result text.
- Measures one-second audio activity windows and combines independent signals into timestamped highlight candidates.
- Saves the structured candidate timeline in the control-plane SQLite database.
- Polls for preview requests for its own staged jobs after analysis.
- Revalidates the job-scoped scratch path and source file size, then uses FFmpeg to create a 4–18-second review proxy with its longest edge capped at 640 pixels, preserving portrait or landscape orientation.
- Uploads only the low-resolution proxy through the worker-authenticated API; the control plane stores it under the persistent application data volume for authenticated browser playback.
- Removes the temporary local preview after upload. Raw SMB recordings remain read-only and are never sent to the AI provider or served from the control plane.

**This milestone supports analysis, creative planning and source-cut review only.** It records explicit human approval but does not render final videos, upload exports, or mark jobs completed.

## Native run (Windows or Linux)

Install Python 3.11+, FFmpeg/FFprobe, and Tesseract OCR (English language data), then:

```powershell
cd worker
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:SAVAGE_API_URL = "https://util.pve.ikoyski.top:9449"
$env:SAVAGE_WORKER_TOKEN = "<same-token-as-control-plane>"
$env:SAVAGE_WORKER_NAME = "SAM-LAPTOP-renderer"
$env:SAVAGE_RAW_DIR = "Z:\gameplay-channel\raw"
$env:SAVAGE_SCRATCH_DIR = "D:\SavageEditor\scratch"
python -m savage_worker.agent
```

Use a unique, stable `SAVAGE_WORKER_NAME` for each machine. The generated worker ID is based on this name and remains stable across container recreation. On Linux, use the equivalent mount point and export the same variables.

## Container run

The included Dockerfile is a Linux worker image. Mount the host's SMB mount into `/media/raw:ro` and a local SSD directory into `/scratch`. Set `SAVAGE_MIN_FREE_BYTES` to adjust the default 512 MiB scratch reserve when needed.

Keep the existing Ollama service unchanged. This worker does not load local AI models or connect to Ollama. GPU passthrough and NVENC encoding are not used by the analysis milestone.
