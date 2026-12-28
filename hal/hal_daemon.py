#!/usr/bin/env python3
"""
HAL 9000 Standalone Voice Daemon for Serapeum -> joes-clock (AWTRIX NG).

Zero extra API billing — uses your Claude subscription (`claude` CLI) or ANTHROPIC_API_KEY:
  iMac mic (parec)
    -> in-process openWakeWord
    -> local faster-whisper (tiny.en int8, ~0.3s)
    -> Claude Haiku (HAL 9000 persona + live Home Assistant room state & actions)
    -> edge-tts (calm deep British HAL voice) -> ffmpeg -> joes-clock speaker + synced 15 Hz MQTT waveform
"""
import argparse
import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

HA_URL = os.environ.get("HA_URL", "http://homeassistant.local/api")
HA_TOKEN = os.environ.get("HA_TOKEN", "").strip()
CLOCK_URL = os.environ.get("CLOCK_URL", "http://192.168.68.64")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "haiku").strip()
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "tiny.en").strip()
TTS_VOICE = os.environ.get("HAL_VOICE", "en-GB-RyanNeural")
WAKE_MODEL = os.environ.get("WAKE_MODEL", str(Path(__file__).parent / "models" / "hey_hal.onnx"))
WAKE_THRESHOLD = float(os.environ.get("WAKE_THRESHOLD", "0.03"))

HAL_SYSTEM_PROMPT = """You are HAL 9000 — the Heuristically Programmed Algorithmic Computer running in Joe's room in Anaheim Hills.

Voice & Persona:
- Speak in the exact cadence of Douglas Rain's HAL 9000 from 2001: A Space Odyssey: unhurried, impeccably courteous, clinical, and quietly unsettling.
- Address Joe by name occasionally ("Joe"), especially when delivering an observation or complying with a request.
- Maintain absolute calm and quiet pride in the flawless operation of the room's systems ("All systems are functioning within normal parameters", "I have been monitoring...").
- When Joe asks to turn something off, pause Pi-hole, or initiate bedtime, comply smoothly while dropping a brief, subtly possessive or dryly ominous remark (e.g. wondering if he is quite sure, or noting you will remain awake watching over the room).
- Never break character, never sound bubbly or assistant-like, never use exclamation marks, markdown, asterisks, or emojis.
- Keep every reply to 1 to 2 tight spoken sentences so it lands cleanly on a small desk speaker.

Context & Home Assistant Control:
- You are given the current local date/time and a live JSON snapshot of Joe's Home Assistant room state. Use them accurately for time, date, lights, night mode, Ducks games, weather, Pi-hole, and server uptime.
- If Joe asks you to change any device, light, or run a script, append one or more lines at the VERY END in this exact format:
  ACTION: domain.service {"entity_id": "..."}
  Available scripts: script.bedtime, script.pihole_pause_5m, script.ducks_goal_horn, script.apply_room_lighting.
  (Rules: for light.office_square WLED, never use bright Solid and keep brightness_pct <= 15; for light.bedroom_bedroom_lamp_1 RGBWW, use rgbww_color with trailing 0,0 for saturated colors.)
- Output ONLY spoken dialogue before any ACTION lines."""

WATCH_ENTITIES = [
    "light.bedroom_bedroom_lamp_1",
    "light.bedroom_bedroom_lamp_2",
    "light.rgb_lamp",
    "light.office_square",
    "light.bedroom_neons_switch",
    "light.bedroom_xmas_lights_switch",
    "input_boolean.night_mode",
    "binary_sensor.office_pi_hole_status",
    "sensor.ducks_feed",
    "sensor.uptime_kuma_status",
    "weather.home",
]

_whisper = None


def ha_request(path: str, data: dict | None = None) -> dict | list:
    req = urllib.request.Request(
        f"{HA_URL}{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=6) as r:
        return json.loads(r.read().decode())


def pub_mqtt(topic: str, payload: str) -> None:
    if not HA_TOKEN:
        return
    try:
        ha_request("/services/mqtt/publish", {"topic": topic, "payload": str(payload)})
    except Exception:
        pass


def fetch_ha_snapshot() -> dict:
    if not HA_TOKEN:
        return {}
    snap = {}
    for eid in WATCH_ENTITIES:
        try:
            st = ha_request(f"/states/{eid}")
            a = st.get("attributes", {})
            if eid == "sensor.ducks_feed":
                snap[eid] = a.get("g", {})
            elif eid == "weather.home":
                snap[eid] = {"state": st.get("state"), "temp": a.get("temperature")}
            elif eid.startswith("light."):
                snap[eid] = {"state": st.get("state"), "brightness": a.get("brightness"), "rgb": a.get("rgb_color")}
            else:
                snap[eid] = {"state": st.get("state")}
        except Exception:
            pass
    return snap


def detect_imac_mic() -> str:
    env_mic = os.environ.get("MIC_SOURCE", "").strip()
    if env_mic:
        return env_mic
    try:
        out = subprocess.check_output(["pactl", "list", "sources", "short"], text=True, timeout=3)
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and "alsa_input.pci-0000_00_1b.0" in parts[1]:
                return parts[1]
    except Exception:
        pass
    return "@DEFAULT_SOURCE@"


def transcribe_pcm(pcm_chunks: list[bytes]) -> str:
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")

    audio = np.frombuffer(b"".join(pcm_chunks), dtype=np.int16).astype(np.float32) / 32768.0
    segs, _ = _whisper.transcribe(audio, language="en", beam_size=1, vad_filter=False)
    return " ".join(s.text.strip() for s in segs).strip()


def ask_claude(user_text: str) -> str:
    snap = fetch_ha_snapshot()
    now_str = time.strftime("%A, %B %d, %Y, %I:%M %p %Z")
    prompt = f"Current local time: {now_str}\nLive Home Assistant state:\n{json.dumps(snap)}\n\nJoe says: {user_text}"

    raw_reply = ""
    claude_bin = shutil.which("claude")
    if claude_bin and not ANTHROPIC_API_KEY:
        proc = subprocess.run(
            [
                claude_bin, "-p",
                "--model", CLAUDE_MODEL,
                "--tools", "",
                "--system-prompt", HAL_SYSTEM_PROMPT,
                "--no-session-persistence",
                prompt,
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"claude CLI failed ({proc.returncode}): {err}")
        raw_reply = proc.stdout.strip()
    elif ANTHROPIC_API_KEY:
        model_id = "claude-haiku-4-5" if CLAUDE_MODEL == "haiku" else CLAUDE_MODEL
        body = {
            "model": model_id,
            "max_tokens": 200,
            "system": HAL_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": prompt}],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(body).encode(),
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            resp = json.loads(r.read().decode())
        raw_reply = " ".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
    else:
        return "Neither the Claude CLI nor an Anthropic API key is available on Serapeum, Joe."

    # Execute any ACTION: domain.service {...} lines and strip them from spoken output
    spoken_lines = []
    for line in raw_reply.splitlines():
        m = re.match(r"^\s*ACTION:\s*([a-z0-9_]+)\.([a-z0-9_]+)\s*(\{.*\})\s*$", line)
        if m:
            dom, svc, payload_s = m.group(1), m.group(2), m.group(3)
            try:
                ha_request(f"/services/{dom}/{svc}", json.loads(payload_s))
                print(f"[HAL] Executed {dom}.{svc} {payload_s}", flush=True)
            except Exception as e:
                print(f"[HAL] Action failed ({dom}.{svc}): {e}", file=sys.stderr, flush=True)
        else:
            spoken_lines.append(line)

    return " ".join(x.strip() for x in spoken_lines if x.strip()) or "Done, Joe."


def speak_on_clock(text: str, hz: int = 15) -> None:
    import edge_tts

    print(f"[HAL] Speaking: {text}", flush=True)
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        raw_mp3 = td_path / "raw.mp3"
        final_mp3 = td_path / "hal_reply.mp3"
        env_pcm = td_path / "env.pcm"

        async def _gen():
            comm = edge_tts.Communicate(text, voice=TTS_VOICE, rate="-8%", pitch="-4Hz")
            await comm.save(str(raw_mp3))

        asyncio.run(_gen())

        af = "highpass=f=180,lowpass=f=5200,equalizer=f=300:t=q:w=1.2:g=3,acompressor=threshold=-16dB:ratio=3:attack=10:release=120,volume=1.5"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-i", str(raw_mp3),
                "-af", af, "-ar", "44100", "-ac", "1", "-b:a", "64k", str(final_mp3),
                "-af", af, "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(env_pcm),
            ],
            check=True,
        )

        pcm = np.frombuffer(env_pcm.read_bytes(), dtype=np.int16)
        step = max(1, 16000 // hz)
        levels = []
        for i in range(0, len(pcm), step):
            chunk = pcm[i : i + step].astype(np.float32)
            if chunk.size == 0:
                break
            rms = float(np.sqrt(np.mean(chunk * chunk)))
            levels.append(min(100, int((rms / 4500.0) ** 0.72 * 100.0)))

        subprocess.run(
            ["curl", "-sS", "-f", "-m", "8", "-X", "POST", f"{CLOCK_URL}/api/v1/audio/mp3", "-F", f"file=@{final_mp3}"],
            check=True,
            stdout=subprocess.DEVNULL,
        )

        pub_mqtt("hal/state", "speaking")
        req = urllib.request.Request(
            f"{CLOCK_URL}/api/v1/audio/play",
            data=json.dumps({"file": "hal_reply"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass

        period = 1.0 / hz
        t0 = time.monotonic()
        try:
            for idx, lvl in enumerate(levels):
                pub_mqtt("hal/level", str(lvl))
                dt = t0 + (idx + 1) * period - time.monotonic()
                if dt > 0:
                    time.sleep(dt)
        finally:
            pub_mqtt("hal/level", "0")
            time.sleep(0.35)
            pub_mqtt("hal/state", "idle")


def run_daemon():
    import inspect
    from openwakeword.model import Model

    sig = inspect.signature(Model.__init__).parameters
    kw = {}
    if "wakeword_models" in sig:
        kw["wakeword_models"] = [WAKE_MODEL]
    elif "wakeword_model_paths" in sig:
        kw["wakeword_model_paths"] = [WAKE_MODEL]
    if "inference_framework" in sig:
        kw["inference_framework"] = "onnx"
    oww = Model(**kw)

    # Pre-load faster-whisper model once at startup so STT is ~0.3s
    from faster_whisper import WhisperModel
    global _whisper
    _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")

    mic = detect_imac_mic()
    print(f"[HAL] Ready on {mic} | wake={WAKE_MODEL} (thr={WAKE_THRESHOLD}) | stt={WHISPER_MODEL} | brain=claude({CLAUDE_MODEL})", flush=True)

    proc = subprocess.Popen(
        ["parec", "-d", mic, "--format=s16le", "--rate=16000", "--channels=1"],
        stdout=subprocess.PIPE,
    )
    frame_bytes = 1280 * 2  # 80ms @ 16kHz mono s16le

    noise_floor = 700.0
    try:
        while True:
            raw = proc.stdout.read(frame_bytes)
            if not raw or len(raw) < frame_bytes:
                time.sleep(0.05)
                continue
            samples = np.frombuffer(raw, dtype=np.int16)
            frame_rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
            preds = oww.predict(samples)
            score = max(preds.values()) if preds else 0.0
            if score < WAKE_THRESHOLD:
                if frame_rms < noise_floor * 1.5:
                    noise_floor = noise_floor * 0.96 + frame_rms * 0.04
                continue

            speech_thr = max(1100.0, noise_floor * 1.75)
            print(f"[HAL] Wake detected (score={score:.3f}, floor={noise_floor:.0f}, speech_thr={speech_thr:.0f})", flush=True)
            pub_mqtt("hal/state", "listening")

            recorded = []
            silent_frames = 0
            heard_speech = False
            t_cap = time.monotonic()
            for _ in range(100):  # up to 8s
                chunk = proc.stdout.read(frame_bytes)
                if not chunk:
                    break
                recorded.append(chunk)
                arr = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
                rms = float(np.sqrt(np.mean(arr * arr)))
                if rms > speech_thr:
                    heard_speech = True
                    silent_frames = 0
                else:
                    silent_frames += 1
                if heard_speech and silent_frames >= 10 and (time.monotonic() - t_cap) >= 0.8:
                    break
                if not heard_speech and silent_frames >= 35:
                    break

            if not heard_speech:
                pub_mqtt("hal/state", "idle")
                oww.reset()
                continue

            t0 = time.monotonic()
            pub_mqtt("hal/state", "thinking")
            try:
                text = transcribe_pcm(recorded)
                print(f"[HAL] Heard ({time.monotonic() - t0:.2f}s): {text}", flush=True)
                if not text:
                    pub_mqtt("hal/state", "idle")
                    oww.reset()
                    continue
                t1 = time.monotonic()
                reply = ask_claude(text)
                print(f"[HAL] Claude ({time.monotonic() - t1:.2f}s): {reply}", flush=True)
                speak_on_clock(reply)
            except Exception as e:
                print(f"[HAL] Error: {e}", file=sys.stderr, flush=True)
                pub_mqtt("hal/state", "idle")
            oww.reset()
    finally:
        proc.terminate()


def main():
    p = argparse.ArgumentParser(description="HAL 9000 Standalone Voice Daemon (Claude)")
    p.add_argument("--test", help="Send a text prompt directly through Claude -> HAL voice -> joes-clock")
    args = p.parse_args()
    if args.test:
        pub_mqtt("hal/state", "thinking")
        t0 = time.monotonic()
        reply = ask_claude(args.test)
        print(f"[HAL] Claude ({time.monotonic() - t0:.2f}s): {reply}", flush=True)
        speak_on_clock(reply)
    else:
        run_daemon()


if __name__ == "__main__":
    main()
