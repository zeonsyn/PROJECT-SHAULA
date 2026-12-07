#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "=================================================="
echo "  Companion OS // Self-Contained Local AI Setup"
echo "  Whisper STT + Kokoro TTS + Qwen3-VL 2B Multimodal"
echo "=================================================="

# 1. Check for python3
if ! command -v python3 >/dev/null 2>&1; then
    echo "[-] Error: python3 is not installed or not in PATH."
    echo "    Please install Python 3.9+ and try again."
    exit 1
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
echo "[+] Detected Python $PYTHON_VERSION"

# 2. Create virtual environment
VENV_DIR="$DIR/.venv"
if [ ! -d "$VENV_DIR" ]; then
    echo "[+] Creating virtual environment at $VENV_DIR..."
    if ! python3 -m venv "$VENV_DIR" 2>/dev/null; then
        echo "[-] Failed to create venv. If on Debian/Ubuntu, run: sudo apt install python3-venv"
        exit 1
    fi
else
    echo "[+] Existing virtual environment found at $VENV_DIR."
fi

# 3. Upgrade pip and install required dependencies
echo "[+] Installing faster-whisper, kokoro-onnx, soundfile, fastapi, uvicorn, huggingface_hub..."
"$VENV_DIR/bin/pip" install --upgrade pip --quiet
"$VENV_DIR/bin/pip" install \
    "faster-whisper>=1.1.0" \
    "kokoro-onnx" \
    "soundfile" \
    "fastapi" \
    "uvicorn[standard]" \
    "python-multipart" \
    "huggingface_hub" \
    --quiet

# 4. Create directories
BIN_DIR="$DIR/bin"
MODELS_DIR="$DIR/models"
WHISPER_DIR="$MODELS_DIR/whisper"
KOKORO_DIR="$MODELS_DIR/kokoro"
QWEN_DIR="$MODELS_DIR/qwen3-vl"
mkdir -p "$BIN_DIR" "$WHISPER_DIR" "$KOKORO_DIR" "$QWEN_DIR"

# 5. Pre-download faster-whisper model into ./models/whisper
echo "[+] Pre-downloading faster-whisper base.en into ./models/whisper..."
"$VENV_DIR/bin/python" -c "
import os
from faster_whisper.utils import download_model
output_dir = '$WHISPER_DIR'
print(f'    Downloading/verifying base.en model in {output_dir}...')
download_model('base.en', output_dir=output_dir)
print('    Whisper model ready and bundled.')
"

# 6. Pre-download Kokoro TTS model and voices into ./models/kokoro
echo "[+] Downloading Kokoro TTS models into ./models/kokoro..."
KOKORO_MODEL="$KOKORO_DIR/kokoro-v1.0.onnx"
KOKORO_VOICES="$KOKORO_DIR/voices-v1.0.bin"

if [ ! -f "$KOKORO_MODEL" ]; then
    echo "    Downloading kokoro-v1.0.onnx (~310MB)..."
    curl -L --progress-bar -o "$KOKORO_MODEL" \
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
else
    echo "    kokoro-v1.0.onnx already exists."
fi

if [ ! -f "$KOKORO_VOICES" ]; then
    echo "    Downloading voices-v1.0.bin (~28MB)..."
    curl -L --progress-bar -o "$KOKORO_VOICES" \
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"
else
    echo "    voices-v1.0.bin already exists."
fi

# 7. Setup llama-server in ./bin/
echo "[+] Checking for local llama-server in $BIN_DIR/..."
if [ ! -x "$BIN_DIR/llama-server" ]; then
    if command -v llama-server >/dev/null 2>&1; then
        SYS_LLAMA="$(command -v llama-server)"
        echo "    Copying host llama-server ($SYS_LLAMA) into ./bin/..."
        cp -p "$SYS_LLAMA" "$BIN_DIR/"
        cp -p /usr/lib/libllama*.so* "$BIN_DIR/" 2>/dev/null || true
        cp -p /usr/lib/libggml*.so* "$BIN_DIR/" 2>/dev/null || true
        cp -p /usr/lib/libmtmd*.so* "$BIN_DIR/" 2>/dev/null || true
    else
        echo "    Downloading llama-server release from GitHub..."
        TMP_ZIP="/tmp/llama_release.zip"
        curl -L -o "$TMP_ZIP" "https://github.com/ggml-org/llama.cpp/releases/latest/download/llama-bin-ubuntu-x64.zip" 2>/dev/null || \
        curl -L -o "$TMP_ZIP" "https://github.com/ggml-org/llama.cpp/releases/latest/download/llama-server-ubuntu-x64.zip" 2>/dev/null || true
        if [ -f "$TMP_ZIP" ] && [ -s "$TMP_ZIP" ]; then
            unzip -qo "$TMP_ZIP" -d "$BIN_DIR/"
            rm -f "$TMP_ZIP"
        fi
    fi
    chmod +x "$BIN_DIR/llama-server" 2>/dev/null || true
fi

if [ -x "$BIN_DIR/llama-server" ]; then
    echo "    llama-server ready in $BIN_DIR/llama-server"
else
    echo "    [!] Warning: llama-server could not be installed to ./bin/. Ensure llama-server is installed in PATH."
fi

# 8. Pre-download Qwen3-VL-2B-Instruct GGUF and vision mmproj into ./models/qwen3-vl
echo "[+] Checking Qwen3-VL-2B-Instruct offline model files in $QWEN_DIR..."
"$VENV_DIR/bin/python" -c "
import os
target_dir = '$QWEN_DIR'
files = ['Qwen3VL-2B-Instruct-Q4_K_M.gguf', 'mmproj-Qwen3VL-2B-Instruct-F16.gguf']
missing = [f for f in files if not os.path.isfile(os.path.join(target_dir, f))]

if not missing:
    print('    All Qwen3-VL-2B model files already present.')
else:
    try:
        from huggingface_hub import hf_hub_download
        for f in missing:
            print(f'    Downloading {f} via huggingface_hub...')
            hf_hub_download(repo_id='Qwen/Qwen3-VL-2B-Instruct-GGUF', filename=f, local_dir=target_dir)
            print(f'    {f} ready.')
    except Exception as e:
        print(f'    huggingface_hub failed: {e}. Falling back to curl...')
        import subprocess
        for f in missing:
            dest = os.path.join(target_dir, f)
            url = f'https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/main/{f}'
            print(f'    Downloading {f} via curl...')
            subprocess.run(['curl', '-L', '--progress-bar', '-o', dest, url], check=True)
"

# --------------------------------------------------
# Optional Qwen Web Proxy (SternI/qwen-web-proxy)
# --------------------------------------------------
BRIDGE_DIR="$DIR/qwen-web-proxy"
if [ ! -d "$BRIDGE_DIR/.git" ]; then
    echo "[+] Cloning qwen-web-proxy into $BRIDGE_DIR..."
    git clone https://github.com/SternI/qwen-web-proxy.git "$BRIDGE_DIR"
else
    echo "[i] Updating existing qwen-web-proxy..."
    git -C "$BRIDGE_DIR" pull --ff-only || true
fi

if [ ! -d "$BRIDGE_DIR/.venv" ]; then
    echo "[+] Creating isolated .venv for qwen-web-proxy..."
    python3 -m venv "$BRIDGE_DIR/.venv"
fi

echo "[+] Installing qwen-web-proxy dependencies..."
"$BRIDGE_DIR/.venv/bin/pip" install --upgrade pip
if [ -f "$BRIDGE_DIR/requirements.txt" ]; then
    "$BRIDGE_DIR/.venv/bin/pip" install -r "$BRIDGE_DIR/requirements.txt"
else
    "$BRIDGE_DIR/.venv/bin/pip" install aiohttp
fi

echo "=================================================="
echo "  Installation Complete!"
echo "  Whisper STT  : ./models/whisper"
echo "  Kokoro TTS   : ./models/kokoro"
echo "  Qwen3-VL 2B  : ./models/qwen3-vl"
echo "  llama-server : ./bin/llama-server"
echo "  100% offline multimodal AI ready."
echo "=================================================="
echo "Qwen Web Proxy: Install qwen-bridge.user.js in Tampermonkey/Violentmonkey inside Brave and open https://chat.qwen.ai"
echo "You can now run: ./launch.sh"
echo "=================================================="
