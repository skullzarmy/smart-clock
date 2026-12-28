#!/usr/bin/env python3
"""
HAL 9000 Audio-Envelope & Voice Bridge for Serapeum -> joes-clock (AWTRIX NG).

Streams real-time RMS vocal amplitude (0..100) over MQTT to `hal/level` and
lifecycle state (`listening` | `thinking` | `speaking` | `idle`) to `hal/state`
so `HAL.ax` on joes-clock renders the glowing crimson eye + live waveform.

Modes:
  --demo              Play a simulated HAL sequence on joes-clock right now
  --speak-file FILE   Stream RMS envelope of a WAV/MP3 file in real time while playing
  --listen-mic        Capture Serapeum's iMac built-in mic via PipeWire (`parec`) and
                      drive HAL's waveform live from your voice (mic test / passthrough)
"""
import argparse
import audioop
import math
import subprocess
import sys
import time
import urllib.request
import json

HA_URL = "http://homeassistant.local/api"
IMAC_MIC = "alsa_input.pci-0000_00_1b.0.analog-stereo"


def publish_mqtt(ha_token: str, topic: str, payload: str) -> None:
    req = urllib.request.Request(
        f"{HA_URL}/services/mqtt/publish",
        data=json.dumps({"topic": topic, "payload": str(payload)}).encode(),
        headers={
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5):
        pass


def stream_pcm_levels(pcm_stream, publish_fn, sample_rate=16000, hz=15, gain=1.0):
    chunk_samples = max(1, sample_rate // hz)
    chunk_bytes = chunk_samples * 2  # s16le mono
    period = 1.0 / hz
    publish_fn("hal/state", "speaking")
    try:
        while True:
            t0 = time.monotonic()
            buf = pcm_stream.read(chunk_bytes)
            if not buf or len(buf) < 2:
                break
            rms = audioop.rms(buf, 2)
            # Log-ish speech scaling so normal voices hit 20..95 cleanly
            norm = min(100, int((rms / 3200.0) ** 0.75 * 100.0 * gain))
            publish_fn("hal/level", str(norm))
            dt = time.monotonic() - t0
            if dt < period:
                time.sleep(period - dt)
    finally:
        publish_fn("hal/level", "0")
        publish_fn("hal/state", "idle")


def run_demo(publish_fn):
    publish_fn("hal/demo", "1")
    print("Triggered 12.5s HAL 9000 demo on joes-clock (hal/demo=1)")


def run_speak_file(path: str, publish_fn, gain: float):
    proc = subprocess.Popen(
        [
            "ffmpeg", "-v", "error", "-i", path,
            "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", "16000", "-"
        ],
        stdout=subprocess.PIPE,
    )
    try:
        stream_pcm_levels(proc.stdout, publish_fn, gain=gain)
    finally:
        proc.terminate()


def run_mic_visualizer(source: str, publish_fn, gain: float):
    proc = subprocess.Popen(
        ["parec", "-d", source, "--format=s16le", "--rate=16000", "--channels=1"],
        stdout=subprocess.PIPE,
    )
    print(f"Streaming live mic ({source}) -> joes-clock HAL waveform. Ctrl+C to stop.")
    try:
        stream_pcm_levels(proc.stdout, publish_fn, gain=gain)
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()


def main():
    p = argparse.ArgumentParser(description="HAL 9000 bridge for joes-clock")
    p.add_argument("--token", required=True, help="Home Assistant Long-Lived Access Token")
    p.add_argument("--demo", action="store_true", help="Trigger built-in HAL.ax demo")
    p.add_argument("--speak-file", help="Stream live waveform envelope from an audio file")
    p.add_argument("--listen-mic", action="store_true", help="Drive HAL waveform from iMac mic")
    p.add_argument("--mic-source", default=IMAC_MIC, help="PipeWire/PulseAudio input source")
    p.add_argument("--gain", type=float, default=1.0, help="Envelope gain multiplier")
    args = p.parse_args()

    pub = lambda t, v: publish_mqtt(args.token, t, v)

    if args.demo:
        run_demo(pub)
    elif args.speak_file:
        run_speak_file(args.speak_file, pub, args.gain)
    elif args.listen_mic:
        run_mic_visualizer(args.mic_source, pub, args.gain)
    else:
        p.print_help()


if __name__ == "__main__":
    main()
