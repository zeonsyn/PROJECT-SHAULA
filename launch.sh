#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

HTTP_PORT=8080
STT_PORT=8000
URL="http://localhost:${HTTP_PORT}/AI.html"
PROFILE_DIR="$DIR/.browser-profile"

VENV_PYTHON="$DIR/.venv/bin/python"
if [ ! -f "$VENV_PYTHON" ]; then
    echo "[!] .venv/bin/python not found. Run ./install.sh first."
    exit 1
fi

# Helper function to check if a port is in use
is_port_in_use() {
    local port="$1"
    if command -v ss >/dev/null 2>&1; then
        ss -tln | grep -q ":${port} "
    elif command -v lsof >/dev/null 2>&1; then
        lsof -i ":${port}" >/dev/null 2>&1
    else
        "$VENV_PYTHON" -c "import socket; s = socket.socket(); s.settimeout(0.5); exit(0 if s.connect_ex(('127.0.0.1', $port)) == 0 else 1)" 2>/dev/null
    fi
}

echo "=================================================="
echo "  Launching Companion OS Desktop"
echo "=================================================="

# 0. Kill any stale app_host.py / stt_server.py processes
echo "[~] Stopping any stale companion processes..."
pkill -f "app_host.py" 2>/dev/null || true
pkill -f "stt_server:app" 2>/dev/null || true
pkill -f "stt_server.py" 2>/dev/null || true
sleep 0.5

# 1. Start App Host & Controller on port 8080
echo "[+] Starting Companion Web Host on port ${HTTP_PORT}..."
nohup "$VENV_PYTHON" "$DIR/app_host.py" >/tmp/companion_host.log 2>&1 &
sleep 1.0
if is_port_in_use "$HTTP_PORT"; then
    echo "[✓] Companion Web Host is up on port ${HTTP_PORT}."
else
    echo "[!] app_host.py may have failed to start. Check /tmp/companion_host.log"
fi

# 2. Launch browser in standalone desktop app mode
echo "[+] Opening Companion OS UI at ${URL}..."

BROWSER_CMD=""
APP_MODE_SUPPORTED=false

# Priority list: Chromium-based standalone app mode first, then general browsers
for b in helium-browser helium brave chromium google-chrome; do
    if command -v "$b" >/dev/null 2>&1; then
        BROWSER_CMD="$b"
        APP_MODE_SUPPORTED=true
        break
    fi
done

if [ -z "$BROWSER_CMD" ]; then
    for b in zen-browser firefox xdg-open gio; do
        if command -v "$b" >/dev/null 2>&1; then
            BROWSER_CMD="$b"
            APP_MODE_SUPPORTED=false
            break
        fi
    done
fi

if [ -n "$BROWSER_CMD" ]; then
    if [ "$APP_MODE_SUPPORTED" = true ]; then
        echo "[+] Launching $BROWSER_CMD in app mode..."
        mkdir -p "$PROFILE_DIR"
        "$BROWSER_CMD" --app="$URL" --user-data-dir="$PROFILE_DIR" >/dev/null 2>&1 &
    elif [ "$BROWSER_CMD" = "gio" ]; then
        gio open "$URL" >/dev/null 2>&1 &
    else
        "$BROWSER_CMD" "$URL" >/dev/null 2>&1 &
    fi
    echo "[✓] Companion OS opened via $BROWSER_CMD"
else
    echo "[!] Could not detect a browser. Please open ${URL} manually in your browser."
fi

echo "=================================================="
echo "  Companion OS Running!"
echo "  URL: ${URL}"
echo "  Voice server can be started/stopped from the UI."
echo "=================================================="
