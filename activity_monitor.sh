#!/usr/bin/env bash

# 1. Focused window + list of all open apps across Hyprland, KDE Plasma, or i3
focused="none"
open_apps="none"

# Auto-recover HYPRLAND_INSTANCE_SIGNATURE if running under Hyprland
if [[ -z "${HYPRLAND_INSTANCE_SIGNATURE:-}" && -d "/run/user/$(id -u)/hypr" ]]; then
    sig="$(ls -t "/run/user/$(id -u)/hypr" 2>/dev/null | head -n1)"
    [[ -n "$sig" ]] && export HYPRLAND_INSTANCE_SIGNATURE="$sig"
fi

if [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]] && command -v hyprctl >/dev/null 2>&1; then
    focused="$(hyprctl activewindow -j 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(f"{d.get(\"class\",\"\")}: {d.get(\"title\",\"\")}".strip(": "))
' 2>/dev/null)"
    open_apps="$(hyprctl clients -j 2>/dev/null | python3 -c '
import sys, json
clients = json.load(sys.stdin)
apps = sorted({c.get("class") for c in clients if c.get("class")})
print(", ".join(apps) if apps else "none")
' 2>/dev/null)"
elif [[ "${XDG_CURRENT_DESKTOP:-}" == *KDE* || -n "${KDE_FULL_SESSION:-}" ]]; then
    if command -v kdotool >/dev/null 2>&1; then
        wid="$(kdotool getactivewindow 2>/dev/null || true)"
        if [[ -n "$wid" ]]; then
            title="$(kdotool getwindowname "$wid" 2>/dev/null || true)"
            cls="$(kdotool getwindowclassname "$wid" 2>/dev/null || true)"
            focused="${cls:+$cls: }$title"
        fi
        open_apps="$(kdotool search --name "" 2>/dev/null | xargs -r -n1 kdotool getwindowclassname 2>/dev/null | sort -u | paste -sd ', ' -)"
    elif command -v qdbus6 >/dev/null 2>&1; then
        focused="$(python3 -c '
import subprocess, tempfile, os, time
tag = f"PLUMWIN_{int(time.time()*1000)}"
js = f"var c = workspace.activeWindow; if (c) {{ console.log(\"{tag}:\" + c.resourceClass + \": \" + c.caption); }}"
with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
    f.write(js); path = f.name
try:
    num = subprocess.check_output(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.loadScript", path], text=True).strip()
    subprocess.run(["qdbus6", "org.kde.KWin", f"/Scripting/Script{num}", "org.kde.kwin.Script.run"], check=False, stdout=subprocess.DEVNULL)
    subprocess.run(["qdbus6", "org.kde.KWin", f"/Scripting/Script{num}", "org.kde.kwin.Script.unload"], check=False, stdout=subprocess.DEVNULL)
    out = subprocess.check_output(["journalctl", "--user", "-n", "15", "-o", "cat", "--no-pager"], text=True)
    for line in reversed(out.splitlines()):
        if tag in line:
            print(line.split(tag + ":", 1)[1].strip())
            break
except Exception:
    pass
finally:
    os.unlink(path)
' 2>/dev/null)"
    fi
elif [[ -n "${DISPLAY:-}" ]] && command -v xdotool >/dev/null 2>&1; then
    wid="$(xdotool getactivewindow 2>/dev/null || true)"
    if [[ -n "$wid" ]]; then
        title="$(xdotool getwindowname "$wid" 2>/dev/null || true)"
        cls="$(xdotool getwindowclassname "$wid" 2>/dev/null || true)"
        focused="${cls:+$cls: }$title"
    fi
    open_apps="$(xdotool search --onlyvisible --name "" 2>/dev/null | xargs -r -n1 xdotool getwindowclassname 2>/dev/null | sort -u | paste -sd ', ' -)"
fi

# Fallback: detect running GUI apps if window list wasn't populated
if [[ -z "$open_apps" || "$open_apps" == "none" ]]; then
    open_apps="$(ps -u "$USER" -o comm= | grep -E '^(brave|firefox|zen-bin|chromium|mpv|vlc|krita|code|alacritty|kitty|konsole|dolphin|discord|steam|antigravity)$' | sort -u | paste -sd ', ' -)"
fi

# 2. Recent shell commands (supports fish, zsh, bash)
recent_cmd="none"
if [[ -f "$HOME/.local/share/fish/fish_history" ]]; then
    recent_cmd="$(grep '^- cmd:' "$HOME/.local/share/fish/fish_history" | tail -n 3 | sed 's/^- cmd: //' | paste -sd ' ; ' -)"
elif [[ -f "$HOME/.zsh_history" ]]; then
    recent_cmd="$(tail -n 3 "$HOME/.zsh_history" | sed 's/^: [0-9]*:[0-9]*;//' | paste -sd ' ; ' -)"
elif [[ -f "$HOME/.bash_history" ]]; then
    recent_cmd="$(tail -n 3 "$HOME/.bash_history" | paste -sd ' ; ' -)"
fi

# 3. RAM & CPU snapshot
mem_used="$(free -h | awk '/^Mem:/ {print $3 "/" $2}')"
load_avg="$(cut -d' ' -f1 /proc/loadavg)"

# 4. Media if playing
media="none"
if command -v playerctl >/dev/null 2>&1; then
    m="$(playerctl metadata --format '{{playerName}} ({{status}}): {{title}}' 2>/dev/null || true)"
    [[ -n "$m" ]] && media="$m"
fi

printf 'Focused: %s\nOpen Apps: %s\nRecent Shell: %s\nSystem: RAM %s | Load %s\nMedia: %s\n' \
    "${focused:-none}" "${open_apps:-none}" "${recent_cmd:-none}" "$mem_used" "$load_avg" "$media"
