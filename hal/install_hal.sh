#!/usr/bin/env bash
set -euo pipefail

# Installs the fast standalone HAL 9000 daemon on Serapeum:
#   iMac mic -> in-process openWakeWord -> Gemini 2.5 Flash (native audio + HA tools)
#   -> edge-tts (calm deep HAL voice) -> joes-clock speaker + synced red eye waveform.

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HAL_DIR="$REPO_DIR/hal"
ENV_FILE="$REPO_DIR/.env"
VENV="$HAL_DIR/.venv-hal"

if [ ! -f "$ENV_FILE" ] && [ -f "$HAL_DIR/.env" ]; then
  mv "$HAL_DIR/.env" "$ENV_FILE"
fi

if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

if [ -z "${HA_TOKEN:-}" ] || [ -z "${GEMINI_API_KEY:-}" ]; then
  cp -n "$REPO_DIR/.env.example" "$ENV_FILE" 2>/dev/null || true
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  echo "Fill in HA_TOKEN and GEMINI_API_KEY in $ENV_FILE, then re-run ./hal/install_hal.sh"
  exit 1
fi

WAKE_MODEL="${WAKE_MODEL:-hey_jarvis}"

echo "[1/4] Cleaning up old Wyoming satellite services & venvs (if any)..."
systemctl --user disable --now hal-satellite.service hal-openwakeword.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/hal-satellite.service" "$HOME/.config/systemd/user/hal-openwakeword.service"
rm -rf "$HAL_DIR/.venv" "$HAL_DIR/.venv-sat" "$HAL_DIR/.venv-oww"

echo "[2/4] Installing standalone HAL venv ($VENV)..."
python3 -m venv "$VENV"
"$VENV/bin/pip" install --upgrade pip wheel
"$VENV/bin/pip" install openwakeword onnxruntime numpy edge-tts

echo "[3/4] Securing $ENV_FILE..."
chmod 600 "$ENV_FILE"

echo "[4/4] Installing & starting hal-daemon.service..."
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/hal-daemon.service" <<EOF
[Unit]
Description=HAL 9000 Standalone Voice Daemon (Gemini 2.5 Flash -> joes-clock)
After=network-online.target pipewire.service

[Service]
Type=simple
EnvironmentFile=$ENV_FILE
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
