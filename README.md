# smart-clock

Custom AWTRIX NG apps, Home Assistant integrations, and HAL 9000 voice/waveform bridge for `joes-clock` (Seeed Studio XIAO ESP32-S3 + 8×32 WS2812B matrix + MAX98357A).

## Layout
- `awtrix/` — Berry apps deployed to `joes-clock` (`/APPS/*.ax`):
  - `HAL.ax` — Glowing crimson HAL 9000 eye + real-time MQTT audio waveform visualizer (`hal/state`, `hal/level`, `hal/demo`)
  - `Ducks.ax` — Live Anaheim Ducks scoreboard, SOG, PP/PK/EN, chicken chants, goal horn & player goal songs
  - `Weather.ax` — Static RGB weather + Hi/Lo gauge
  - `Tezos.ax` — Live XTZ price + 24h trend bar
  - `HourlyGlow.ax` — Day/Night mode manager (`home/night_mode`) & hourly pulse
- `ducks/` — 2026–27 Anaheim Ducks goal song manifest (`manifest.json`), HA Spotify automation deployer (`deploy_spotify_ducks.py`), and local clip builder (`build_and_upload.py`)
- `hal/` — `hal_bridge.py` for `Serapeum` (streams live mic or TTS RMS audio envelope to `joes-clock` over MQTT)

## HAL MQTT Protocol
- `hal/state`: `idle` | `listening` | `thinking` | `speaking`
- `hal/level`: `0`–`100` (vocal amplitude envelope, ~15 Hz)
- `hal/demo`: `1` (runs 12.5s built-in preview cycle on `joes-clock`)
