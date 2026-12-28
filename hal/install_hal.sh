#!/usr/bin/env bash
set -euo pipefail

# Installs the fast standalone HAL 9000 daemon on Serapeum:
#   iMac mic -> in-process openWakeWord -> Gemini 2.5 Flash (native audio + HA tools)
#   -> edge-tts (calm deep HAL voice) -> joes-clock speaker + synced red eye waveform.

if [ -z "${HA_TOKEN:-}" ] || [ -z "${GEMINI_API_KEY:-}" ]; then
  echo "ERROR: Export HA_TOKEN and GEMINI_API_KEY first:"
  echo "  export HA_TOKEN='...'"
  echo "  export GEMINI_API_KEY='...'"
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HAL_DIR="$REPO_DIR/hal"
VENV="$HAL_DIR/.venv-hal"
WAKE_MODEL="${WAKE_MODEL:-hey_jarvis}"

echo "[1/4] Stopping old Wyoming satellite services (if any)..."
systemctl --user disable --now hal-satellite.service hal-openwakeword.service 2>/dev/null || true

echo "[2/4] Installing standalone HAL venv ($VENV)..."
python3 -m venv "$VENV"
"$VENV/bin/pip" install --upgrade pip wheel
"$VENV/bin/pip" install openwakeword onnxruntime numpy edge-tts

echo "[3/4] Writing $HAL_DIR/.env..."
cat > "$HAL_DIR/.env" <<EOF
HA_URL=http://homeassistant.local/api
HA_TOKEN=$HA_TOKEN
CLOCK_URL=http://192.168.68.64
GEMINI_API_KEY=$GEMINI_API_KEY
GEMINI_MODEL=${GEMINI_MODEL:-gemini-2.5-flash}
HAL_VOICE=${HAL_VOICE:-en-GB-RyanNeural}
WAKE_MODEL=$WAKE_MODEL
WAKE_THRESHOLD=${WAKE_THRESHOLD:-0.45}
EOF
chmod 600 "$HAL_DIR/.env"

echo "[4/4] Installing & starting hal-daemon.service..."
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/hal-daemon.service" <<EOF
[Unit]
Description=HAL 9000 Standalone Voice Daemon (Gemini 2.5 Flash -> joes-clock)
After=network-online.target pipewire.service

[Service]
Type=simple
EnvironmentFile=$HAL_DIR/.env
ExecStart=$VENV/bin/python3 $HAL_DIR/hal_daemon.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now hal-daemon.service
sleep 2
systemctl --user --no-pager status hal-daemon.service | head -n 20
