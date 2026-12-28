#!/usr/bin/env python3
"""
HAL 9000 Audio Player & Synced Waveform Streamer for joes-clock (AWTRIX NG).

Used as wyoming-satellite's `--snd-command` (reads raw PCM from stdin) OR
standalone with `--file <wav/mp3>` to test HAL's voice + synced waveform.

Pipeline:
  1. Reads PCM (stdin) or audio file (--file)
  2. Optional HAL 9000 voice treatment (calm slight pitch drop + warm telephone/console EQ)
  3. Encodes 64 kbps mono 44.1 kHz MP3 (`hal_reply.mp3`)
  4. Uploads to joes-clock (/api/v1/audio/mp3)
  5. Starts playback on joes-clock AND streams the matching 15 Hz RMS envelope
     to MQTT `hal/level` so the glowing red eye + waveform track every syllable.
"""
import argparse
import audioop
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

CLOCK_URL = os.environ.get("CLOCK_URL", "http://192.168.68.64")
HA_URL = os.environ.get("HA_URL", "http://homeassistant.local/api")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
CLIP_NAME = "hal_reply"


def publish_mqtt(topic: str, payload: str) -> None:
    if not HA_TOKEN:
        return
    req = urllib.request.Request(
        f"{HA_URL}/services/mqtt/publish",
        data=json.dumps({"topic": topic, "payload": str(payload)}).encode(),
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=4):
            pass
    except Exception:
        pass


def compute_envelope(pcm_bytes: bytes, sample_rate: int = 16000, hz: int = 15) -> list[int]:
    step = max(1, sample_rate // hz) * 2  # s16le mono = 2 bytes/sample
    levels = []
    for i in range(0, len(pcm_bytes), step):
        chunk = pcm_bytes[i : i + step]
        if len(chunk) < 2:
            break
        rms = audioop.rms(chunk, 2)
        norm = min(100, int((rms / 4500.0) ** 0.72 * 100.0))
        levels.append(norm)
    return levels


def main():
    p = argparse.ArgumentParser(description="Play HAL reply on joes-clock with synced waveform")
    p.add_argument("--rate", type=int, default=22050, help="Input PCM sample rate (stdin mode)")
    p.add_argument("--channels", type=int, default=1, help="Input PCM channels (stdin mode)")
    p.add_argument("--file", help="Play an existing audio file instead of reading stdin PCM")
    p.add_argument("--hal-voice", action="store_true", help="Apply subtle calm/deep HAL 9000 pitch & EQ")
    p.add_argument("--hz", type=int, default=15, help="Waveform envelope update rate (Hz)")
    args = p.parse_args()

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        mp3_path = td_path / f"{CLIP_NAME}.mp3"
        env_pcm_path = td_path / "env.pcm"

        # Subtle calm HAL 9000 filter: ~7% deeper/slower, crisp mid-low warmth, normalized loud for 4-ohm speaker
        hal_filter = (
            "asetrate=22050*0.92,aresample=44100,atempo=1.02,"
            "highpass=f=180,lowpass=f=5200,equalizer=f=320:t=q:w=1.2:g=3,"
            "acompressor=threshold=-16dB:ratio=3:attack=10:release=120,volume=1.5"
        )
        base_filter = (
            "highpass=f=180,acompressor=threshold=-16dB:ratio=3:attack=10:release=120,volume=1.4"
        )
        af = hal_filter if args.hal_voice else base_filter

        if args.file:
            in_args = ["-i", args.file]
            if args.hal_voice:
                # Resample to 22050 first so asetrate=22050*0.92 is consistent regardless of input rate
                af = "aresample=22050," + hal_filter
            stdin_data = None
        else:
            stdin_data = sys.stdin.buffer.read()
            print(f"[HAL] received {len(stdin_data)} bytes of PCM (rate={args.rate} ch={args.channels})", file=sys.stderr, flush=True)
            if not stdin_data:
                print("[HAL] empty PCM from wyoming-satellite, aborting", file=sys.stderr, flush=True)
                return
            in_args = [
                "-f", "s16le",
                "-ar", str(args.rate),
                "-ac", str(args.channels),
                "-i", "pipe:0",
            ]
            if args.hal_voice and args.rate != 22050:
                af = "aresample=22050," + hal_filter

        # 1. Encode MP3 for joes-clock AND 16 kHz mono PCM for exact envelope extraction in one pass
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            *in_args,
            "-af", af,
            "-ar", "44100", "-ac", "1", "-b:a", "64k", str(mp3_path),
            "-af", af,
            "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(env_pcm_path),
        ]
        subprocess.run(cmd, input=stdin_data, check=True)

        pcm = env_pcm_path.read_bytes()
        levels = compute_envelope(pcm, sample_rate=16000, hz=args.hz)
        if not levels:
            return

        # 2. Upload MP3 to joes-clock
        print(f"[HAL] encoded {mp3_path.stat().st_size}B MP3 ({len(levels)} env frames), uploading to {CLOCK_URL}", file=sys.stderr, flush=True)
        subprocess.run(
            ["curl", "-sS", "-f", "-m", "8", "-X", "POST", f"{CLOCK_URL}/api/v1/audio/mp3", "-F", f"file=@{mp3_path}"],
            check=True,
        )

        # 3. Start playback on joes-clock & lock HAL eye in speaking mode
        publish_mqtt("hal/state", "speaking")
        req = urllib.request.Request(
            f"{CLOCK_URL}/api/v1/audio/play",
            data=json.dumps({"file": CLIP_NAME}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass

        # 4. Stream synced RMS amplitude envelope at args.hz
        period = 1.0 / args.hz
        t_start = time.monotonic()
        try:
            for idx, lvl in enumerate(levels):
                publish_mqtt("hal/level", str(lvl))
                target = t_start + (idx + 1) * period
                dt = target - time.monotonic()
                if dt > 0:
                    time.sleep(dt)
        finally:
            publish_mqtt("hal/level", "0")
            time.sleep(0.4)
            publish_mqtt("hal/state", "idle")


if __name__ == "__main__":
    main()
