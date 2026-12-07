# PROJECT SHAULA — Autonomous Local/Online Multimodal AI Companion

An experimental, proactive AI desktop companion that combines local speech-to-text (STT), neural text-to-speech (TTS) with OS speech fallback, drop-in local multimodal/LLM inference, and optional browser/web-chat bridge routing. Unlike passive chatbots that only sit idle waiting for a prompt, Project Shaula runs autonomously—observing screen context and activity to proactively initiate conversations and comment on what you are doing—while giving you full freedom to run 100% free locally, route through existing web sessions, or plug in paid APIs.

## Why Project Shaula? & How It Works

Most local AI interfaces are passive wrappers: you type a message, wait for a reply, and nothing happens until you speak again. Project Shaula is built around **proactive presence** and **hybrid routing**:

* **Autonomous Vision & Screen Awareness:** Background monitoring (`activity_monitor.sh`) and multimodal vision-language support (`Qwen3-VL-2B-Instruct` or compatible `mmproj` GGUFs) let the companion see active context on your desktop and naturally chime in with spontaneous comments, reactions, or reminders without needing a manual prompt.
* **Run Free, Local, or Online—Your Choice:** Switch seamlessly between zero-cost offline execution (`llama-server` with local GGUF weights), zero-cost web-chat sessions via experimental Tampermonkey browser bridges, or any OpenAI-compatible local/paid endpoint.
* **Full Voice-to-Voice Loop:** Speak naturally via the local `faster-whisper` STT server and receive spoken replies through `kokoro-onnx` neural voices—with automatic fallback to system speech synthesis (`speech-dispatcher` / `espeak-ng`) so voice output always works out of the box.
* **Persistent Memory & Scheduling:** Built-in local JSON state tracks conversation context, live time awareness, and scheduled alarms/events on your machine without locking your data into a cloud database.

### System Architecture

┌─────────────────────────────────────────────────────────────────────────┐
│                        AI.html (Desktop Companion UI)                   │   [use launch.sh to start]
└───────────────────┬─────────────────────────────────┬───────────────────┘
                    │                                 │
        ┌───────────▼───────────┐         ┌───────────▼───────────┐
        │   stt_server.py       │         │     app_host.py       │
        │ (faster-whisper STT)  │         │ (Orchestrator & TTS)  │
        └───────────────────────┘         └─────┬─────┬─────┬─────┘
                                                │     │     │
                 ┌──────────────────────────────┘     │     └─────────────────────────┐
                 ▼                                    ▼                               ▼
     ┌───────────────────────┐            ┌───────────────────────┐       ┌───────────────────────┐
     │  llama-server (Local) │            │  Kokoro / OS Speech   │       │  Optional Web Bridges │
     │  GGUF + Vision (mmproj)│           │  (Neural TTS Output)  │       │  (Brave Tampermonkey) │
     └───────────────────────┘            └───────────────────────┘       |     / google API      |
                                                                          └───────────────────────┘

## Quick Start
1. Make setup and launch scripts executable and run the installer:
   ```bash
   chmod +x install.sh launch.sh
   ./install.sh
Start the application:

Bash
./launch.sh
Models, Voices & Drop-In Setup
1. Automatic Downloads vs. Drop-In Local Models
Automatic setup: Running ./install.sh creates .venv, places llama-server into ./bin/, downloads faster-whisper (base.en) into ./models/whisper/, downloads Kokoro TTS files into ./models/kokoro/, and fetches Qwen3-VL-2B-Instruct GGUF and vision files into ./models/qwen3-vl/.

Adding drop-in local models: Drop extra .gguf model weights (and matching mmproj vision projector files, if using a multimodal model) into ./models/ or a subfolder under ./models/, then select or point to that file in your launch/config settings. Large weight and binary files (*.gguf, *.onnx, *.bin, *.so) are excluded via .gitignore so they stay local on your machine.

2. Voice Models & Custom Voices
Default voice download: ./install.sh downloads kokoro-v1.0.onnx and voices-v1.0.bin into ./models/kokoro/ automatically.

OS speech fallback: On a clean Arch/CachyOS install (or similar Linux distributions), install system speech packages with:

Bash
sudo pacman -S speech-dispatcher espeak-ng
Custom voices: Place additional voice files in ./voices/ according to the active TTS backend/format. Large .safetensors voice files are ignored in .gitignore so personal or custom voice packs are not pushed to Git.

Speech-to-Text (STT) Server
To run the local Whisper STT backend manually on loopback:

Bash
.venv/bin/uvicorn stt_server:app --host 127.0.0.1 --port 8000
Optional Web Bridges & Tampermonkey Setup (Brave)
Web bridges let the companion route requests through an active browser session instead of—or alongside—local models. They are optional and experimental.

Step-by-Step Setup in Brave
Install Tampermonkey or Violentmonkey:
Open Brave and install Tampermonkey (or Violentmonkey as an open-source alternative) from the Chrome Web Store. Confirm the extension icon appears next to Brave's address bar and opens its menu or dashboard when clicked.

Create and Save the Userscript:
Open your userscript manager's Dashboard, click + (Create a new script), replace any starter template with the full contents of qwen-bridge.user.js (from ./qwen-web-proxy) or deepseek_bridge.user.js, and save (Ctrl + S or the save icon). Confirm the script is listed as Enabled in the dashboard with no syntax errors.

Start the Proxy and Open Web Chat:
Start ./launch.sh (or run qwen-proxy.py on 127.0.0.1:1338 when using the Qwen bridge), then open https://chat.qwen.ai (or https://chat.qwenlm.ai / your target web chat interface) in Brave, log in, and keep that tab open and active while using the bridge. For the Qwen bridge, confirm the bottom-right status badge shows Bridge: Connected (Ready).

Reconnect or Reset When Needed:
If the badge shows disconnected, click the badge directly to reconnect. To start a fresh conversation session from your client prompt, send /clear, /reset, or /new and confirm the badge stays connected or a clean chat thread starts without errors.

Third-Party Tools & Attribution
This repository contains orchestration and interface files. External models, binaries, and helper projects are fetched or used separately under their own licenses:

llama.cpp (llama-server) — Local GGUF inference runtime

faster-whisper — Local speech-to-text transcription

kokoro-onnx — Local neural text-to-speech synthesis

Qwen3-VL-2B-Instruct — Multimodal vision-language model weights

qwen-web-proxy — Optional local proxy helper

Disclaimer & Experimental Notice
This project is an experimental personal research tool provided as-is, without warranty of any kind.

Local Execution: Local STT, TTS, OS speech fallback, and local model inference run on your own machine.

Experimental Web Bridges: Any browser userscript or web-chat bridge (qwen-web-proxy, deepseek_bridge.user.js) is unofficial, experimental, and relies on third-party web interfaces that may change at any time. Users who enable or modify these bridges are solely responsible for complying with applicable laws and the Terms of Service, account rules, and rate limits of any external platform.
