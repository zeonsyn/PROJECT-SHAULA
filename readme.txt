# PROJECT SHAULA — Local Multimodal AI Companion

An experimental local AI desktop companion combining speech-to-text (STT), text-to-speech (TTS) with OS speech fallback, local multimodal/LLM inference via drop-in models, and optional browser/web-chat bridge routing.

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
