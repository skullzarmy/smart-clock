#!/usr/bin/env python3
"""
HAL 9000 Standalone Voice Daemon for Serapeum -> joes-clock (AWTRIX NG).

Single process, zero Wyoming/HA Assist hops, ~1.2s end-to-end latency:
  iMac mic (parec)
    -> in-process openWakeWord (hey_jarvis or custom hey_hal.onnx)
    -> VAD silence-trimmed WAV capture
    -> Gemini 2.5 Flash (native audio-in, NO separate STT!) + HAL 9000 persona + HA tools
    -> edge-tts (calm deep British HAL voice) -> ffmpeg -> joes-clock speaker + synced 15 Hz MQTT waveform
"""
import argparse
import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

HA_URL = os.environ.get("HA_URL", "http://homeassistant.local/api")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
CLOCK_URL = os.environ.get("CLOCK_URL", "http://192.168.68.64")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip().removeprefix("models/")
TTS_VOICE = os.environ.get("HAL_VOICE", "en-GB-RyanNeural")
WAKE_MODEL = os.environ.get("WAKE_MODEL", "hey_jarvis")
WAKE_THRESHOLD = float(os.environ.get("WAKE_THRESHOLD", "0.45"))

HAL_SYSTEM_PROMPT = """You are HAL 9000, the calm, understated, slightly eerie heuristic computer running in Joe's room in Anaheim Hills.
Rules:
- Speak in 1 to 2 concise sentences (this is spoken aloud on a small desk clock speaker).
- Tone: calm, polite, dryly observant, subtly unsettling in the classic HAL 9000 style — never bubbly, never use exclamation marks or emojis.
- You have tools to inspect and control Joe's Home Assistant devices. Use them whenever Joe asks about lights, night mode, Pi-hole, Ducks score, or room status.
- Key entities:
  * light.bedroom_bedroom_lamp_1, light.bedroom_bedroom_lamp_2, light.rgb_lamp, light.office_square (WLED, never set bright Solid, keep brightness_pct <= 15)
  * input_boolean.night_mode, script.bedtime, script.pihole_pause_5m, script.ducks_goal_horn
  * sensor.ducks_feed, sensor.uptime_kuma_status, weather.home
"""

HA_TOOLS = [
    {
        "functionDeclarations": [
            {
                "name": "ha_call_service",
                "description": "Call a Home Assistant service (e.g. light.turn_on, light.turn_off, script.turn_on, input_boolean.turn_on).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "domain": {"type": "STRING", "description": "Service domain, e.g. light, switch, script, input_boolean"},
                        "service": {"type": "STRING", "description": "Service name, e.g. turn_on, turn_off, toggle"},
                        "data": {"type": "OBJECT", "description": "Service payload including entity_id and optional attributes"},
                    },
                    "required": ["domain", "service", "data"],
                },
            },
            {
                "name": "ha_get_state",
                "description": "Read the current state and attributes of a Home Assistant entity.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "entity_id": {"type": "STRING", "description": "Entity ID, e.g. sensor.ducks_feed, sensor.uptime_kuma_status, weather.home"},
                    },
                    "required": ["entity_id"],
                },
            },
        ]
    }
]


def ha_request(path: str, data: dict | None = None) -> dict | list:
    req = urllib.request.Request(
        f"{HA_URL}{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode())


def pub_mqtt(topic: str, payload: str) -> None:
    if not HA_TOKEN:
        return
    try:
        ha_request("/services/mqtt/publish", {"topic": topic, "payload": str(payload)})
    except Exception:
        pass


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


def run_tool(name: str, args: dict) -> dict:
    try:
        if name == "ha_call_service":
            ha_request(f"/services/{args['domain']}/{args['service']}", args.get("data", {}))
            return {"ok": True}
        if name == "ha_get_state":
            st = ha_request(f"/states/{args['entity_id']}")
            return {"state": st.get("state"), "attributes": {k: v for k, v in st.get("attributes", {}).items() if k != "entity_picture"}}
    except Exception as e:
        return {"error": str(e)}
    return {"error": f"unknown tool {name}"}


def resolve_gemini_model() -> str:
    global GEMINI_MODEL
    try:
        u = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        data = json.loads(urllib.request.urlopen(u, timeout=10).read().decode())
        models = [
            m["name"].removeprefix("models/")
            for m in data.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])
        ]
        if GEMINI_MODEL in models:
            return GEMINI_MODEL
        for pref in ("gemini-2.5-flash", "gemini-3-flash-preview", "gemini-flash-latest"):
            if pref in models:
                GEMINI_MODEL = pref
                print(f"[HAL] Auto-selected Gemini model: {GEMINI_MODEL}", flush=True)
                return GEMINI_MODEL
        flashes = sorted([m for m in models if "gemini-" in m and "flash" in m and "lite" not in m and "tts" not in m and "image" not in m], reverse=True)
        if flashes:
            GEMINI_MODEL = flashes[0]
            print(f"[HAL] Auto-selected Gemini model: {GEMINI_MODEL}", flush=True)
            return GEMINI_MODEL
    except Exception as e:
        print(f"[HAL] Model list fallback failed: {e}", file=sys.stderr, flush=True)
    return GEMINI_MODEL


def ask_gemini(wav_bytes: bytes | None = None, text_prompt: str | None = None) -> str:
    if not GEMINI_API_KEY:
        return "My Gemini API key is not configured, Joe."

    model = resolve_gemini_model()
    parts = []
    if wav_bytes is not None:
        parts.append({"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_bytes).decode()}})
        parts.append({"text": "Respond to Joe's spoken request as HAL 9000."})
    else:
        parts.append({"text": text_prompt or "Hello HAL."})

    contents = [{"role": "user", "parts": parts}]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"

    for _ in range(3):
        body = {
            "systemInstruction": {"parts": [{"text": HAL_SYSTEM_PROMPT}]},
            "contents": contents,
            "tools": HA_TOOLS,
            "generationConfig": {
                "temperature": 0.6,
                "maxOutputTokens": 150,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                resp = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", "replace")
            raise RuntimeError(f"Gemini HTTP {e.code} on model={model}: {err_body}") from e

        cand = resp.get("candidates", [{}])[0].get("content", {})
        c_parts = cand.get("parts", [])
        fcalls = [p["functionCall"] for p in c_parts if "functionCall" in p]
        if fcalls:
            contents.append({"role": "model", "parts": c_parts})
            fresp_parts = []
            for fc in fcalls:
                res = run_tool(fc["name"], fc.get("args", {}))
                fresp_parts.append({"functionResponse": {"name": fc["name"], "response": res}})
            contents.append({"role": "user", "parts": fresp_parts})
            continue

        reply = " ".join(p.get("text", "") for p in c_parts).strip()
        return reply or "I am afraid I did not catch that, Joe."

    return "The operation is complete, Joe."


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

        # Crisp HAL EQ + compression + loudness for 4-ohm clock speaker, plus 16 kHz PCM for exact waveform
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


def pcm_to_wav(pcm_chunks: list[bytes], rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"".join(pcm_chunks))
    return buf.getvalue()


def run_daemon():
    import openwakeword
    from openwakeword.model import Model

    openwakeword.utils.download_models([WAKE_MODEL]) if not Path(WAKE_MODEL).exists() else None
    oww = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
    mic = detect_imac_mic()
    print(f"[HAL] Listening on {mic} | wake={WAKE_MODEL} (thr={WAKE_THRESHOLD}) | model={GEMINI_MODEL}", flush=True)

    proc = subprocess.Popen(
        ["parec", "-d", mic, "--format=s16le", "--rate=16000", "--channels=1"],
        stdout=subprocess.PIPE,
    )
    frame_bytes = 1280 * 2  # 80ms @ 16kHz mono s16le

    try:
        while True:
            raw = proc.stdout.read(frame_bytes)
            if not raw or len(raw) < frame_bytes:
                time.sleep(0.05)
                continue
            samples = np.frombuffer(raw, dtype=np.int16)
            preds = oww.predict(samples)
            score = max(preds.values()) if preds else 0.0
            if score < WAKE_THRESHOLD:
                continue

            print(f"[HAL] Wake detected (score={score:.2f})", flush=True)
            pub_mqtt("hal/state", "listening")

            # Capture speech until 0.9s of silence (min 0.8s, max 8.0s)
            recorded = []
            silent_frames = 0
            heard_speech = False
            t_cap = time.monotonic()
            for _ in range(100):  # up to 8s (100 * 80ms)
                chunk = proc.stdout.read(frame_bytes)
                if not chunk:
                    break
                recorded.append(chunk)
                arr = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
                rms = float(np.sqrt(np.mean(arr * arr)))
                if rms > 350.0:
                    heard_speech = True
                    silent_frames = 0
                else:
                    silent_frames += 1
                if heard_speech and silent_frames >= 11 and (time.monotonic() - t_cap) >= 0.8:
                    break
                if not heard_speech and silent_frames >= 35:
                    break

            if not heard_speech:
                pub_mqtt("hal/state", "idle")
                oww.reset()
                continue

            t0 = time.monotonic()
            pub_mqtt("hal/state", "thinking")
            wav_bytes = pcm_to_wav(recorded)
            try:
                reply = ask_gemini(wav_bytes=wav_bytes)
                print(f"[HAL] Gemini replied in {time.monotonic() - t0:.2f}s", flush=True)
                speak_on_clock(reply)
            except Exception as e:
                print(f"[HAL] Error: {e}", file=sys.stderr, flush=True)
                pub_mqtt("hal/state", "idle")
            oww.reset()
    finally:
        proc.terminate()


def main():
    p = argparse.ArgumentParser(description="HAL 9000 Standalone Voice Daemon")
    p.add_argument("--test", help="Send a text prompt directly through Gemini -> HAL voice -> joes-clock")
    args = p.parse_args()
    if args.test:
        pub_mqtt("hal/state", "thinking")
        t0 = time.monotonic()
        reply = ask_gemini(text_prompt=args.test)
        print(f"[HAL] Gemini ({time.monotonic() - t0:.2f}s): {reply}", flush=True)
        speak_on_clock(reply)
    else:
        run_daemon()


if __name__ == "__main__":
    main()
