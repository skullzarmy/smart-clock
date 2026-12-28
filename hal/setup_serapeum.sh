#!/usr/bin/env bash
set -euo pipefail

# One-shot setup for HAL 9000 Wyoming Voice Satellite on Serapeum (Ubuntu iMac).
# Uses the iMac's built-in mic -> local openWakeWord -> HA Assist (usbuddy-stt/tts)
# -> joes-clock speaker + glowing crimson HAL eye & synced waveform.

if [ -z "${HA_TOKEN:-}" ]; then
  echo "ERROR: Export HA_TOKEN first, e.g.:"
  echo "  export HA_TOKEN='your_long_lived_token'"
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HAL_DIR="$REPO_DIR/hal"
VENV_SAT="$HAL_DIR/.venv-sat"
VENV_OWW="$HAL_DIR/.venv-oww"
MIC_SOURCE="${MIC_SOURCE:-alsa_input.pci-0000_00_1b.0.analog-stereo}"
WAKE_MODEL="${WAKE_MODEL:-hey_jarvis}"
CLOCK_URL="${CLOCK_URL:-http://192.168.68.64}"

echo "[1/4] Creating isolated Python venvs (satellite + openWakeWord)..."
python3 -m venv "$VENV_SAT"
"$VENV_SAT/bin/pip" install --upgrade pip wheel
"$VENV_SAT/bin/pip" install "git+https://github.com/rhasspy/wyoming-satellite.git"

python3 -m venv "$VENV_OWW"
"$VENV_OWW/bin/pip" install --upgrade pip wheel
"$VENV_OWW/bin/pip" install "git+https://github.com/rhasspy/wyoming-openwakeword.git"

echo "[2/4] Writing environment file ($HAL_DIR/.env)..."
cat > "$HAL_DIR/.env" <<EOF
HA_URL=http://homeassistant.local/api
HA_TOKEN=$HA_TOKEN
CLOCK_URL=$CLOCK_URL
EOF
chmod 600 "$HAL_DIR/.env"

echo "[3/4] Installing systemd user services..."
mkdir -p "$HOME/.config/systemd/user"

cat > "$HOME/.config/systemd/user/hal-openwakeword.service" <<EOF
[Unit]
Description=HAL 9000 openWakeWord Server
After=network-online.target

[Service]
Type=simple
ExecStart=$VENV_OWW/bin/wyoming-openwakeword --uri tcp://127.0.0.1:10400 --preload-model $WAKE_MODEL
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF

cat > "$HOME/.config/systemd/user/hal-satellite.service" <<EOF
[Unit]
Description=HAL 9000 Wyoming Voice Satellite (Serapeum -> joes-clock)
After=network-online.target pipewire.service hal-openwakeword.service
Wants=hal-openwakeword.service

[Service]
Type=simple
EnvironmentFile=$HAL_DIR/.env
ExecStart=$VENV_SAT/bin/wyoming-satellite \
  --name "HAL 9000" \
  --uri tcp://0.0.0.0:10700 \
  --mic-command "parec -d $MIC_SOURCE --format=s16le --rate=16000 --channels=1" \
  --wake-uri tcp://127.0.0.1:10400 \
  --wake-word-name "$WAKE_MODEL" \
  --snd-command "python3 $HAL_DIR/play_on_clock.py --rate 22050 --channels 1 --hal-voice" \
  --snd-command-rate 22050 \
  --detection-command "python3 $HAL_DIR/hal_event.py listening" \
  --stt-stop-command "python3 $HAL_DIR/hal_event.py thinking" \
  --error-command "python3 $HAL_DIR/hal_event.py idle"
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF

echo "[4/4] Enabling and starting HAL services..."
systemctl --user daemon-reload
systemctl --user enable --now hal-openwakeword.service hal-satellite.service
sleep 2
systemctl --user --no-pager status hal-openwakeword.service hal-satellite.service | head -n 30

echo ""
echo "HAL 9000 Wyoming satellite is listening on tcp://$(hostname -I | awk '{print $1}'):10700 (wake word: $WAKE_MODEL)"
