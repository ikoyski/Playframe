# SavageEditor worker

The laptop-side agent is designed to run on Windows or Linux. It initiates outbound requests to the SavageEditor control plane and scans a locally mounted SMB raw folder. Do not configure the worker to scan a UNC path inside the server container; the worker must see the shared-pve mount from the laptop.

## Current foundation behavior

- Scans the configured raw folder recursively.
- Waits until file size and modification time remain unchanged for the stability window.
- Verifies media readability with FFprobe.
- Reports worker heartbeat and capabilities.
- Registers jobs idempotently with the control plane.

The first foundation milestone does not yet claim jobs or render videos. The render execution lifecycle is the next milestone.

## Native run (Windows or Linux)

Install Python 3.11+, FFmpeg/FFprobe, then:

```powershell
cd worker
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:SAVAGE_API_URL = "http://util-pve:8100"
$env:SAVAGE_WORKER_TOKEN = "<same-token-as-control-plane>"
$env:SAVAGE_RAW_DIR = "Z:\gameplay-channel\raw"
$env:SAVAGE_SCRATCH_DIR = "D:\SavageEditor\scratch"
python -m savage_worker.agent
```

Use the mounted drive letter that points to `\\shared-pve.local\shared\gameplay-channel\raw`. On Linux, use the equivalent mount point and export the same environment variables.

## Container run

The included Dockerfile is a Linux worker image. Mount the host's SMB mount into `/media/raw:ro` and a local SSD directory into `/scratch`. GPU passthrough and NVENC configuration are OS/driver specific and will be documented after confirming the laptop OS. For Windows with Docker Desktop, WSL2 GPU support must be validated before relying on hardware encoding.

Keep the existing Ollama service unchanged. This initial worker does not load local AI models or connect to Ollama.
