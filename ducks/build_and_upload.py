#!/usr/bin/env python3
"""
Build & upload stitched Anaheim Ducks goal horn + goal song + player song snippets to joes-clock.

Usage:
  1. Drop source audio files (.mp3/.m4a/.wav/.flac/.ogg) into ./sources/ named by key:
       sources/horn.mp3      (Honda Center Goal Horn)
       sources/goal.mp3      (The Offspring - Coming For You)
       sources/win.mp3       (No Doubt - Hella Good)
       sources/terry.mp3     (Troy Terry - Layla)
       sources/carlsson.mp3  (Leo Carlsson - Drip Too Hard)
       ... (any keys from manifest.json)
  2. Run: python3 build_and_upload.py
     - Stitches: Horn (3.5s) -> Coming For You (5.5s) -> Player Song (8s) per player
     - Encodes 64 kbps mono 44.1 kHz MP3 (~120-140 KB each, all 23+ fit in 4.6 MB SPIFFS)
     - Uploads to joes-clock (/api/v1/audio/mp3) and updates Ducks.ax's loaded clips list
"""

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
SRC_DIR = ROOT / "sources"
OUT_DIR = ROOT / "built"
MANIFEST = json.loads((ROOT / "manifest.json").read_text())

CLOCK_HOSTS = ["http://joes-clock.local", "http://192.168.68.64", "http://192.168.68.61"]
AUDIO_EXTS = (".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac")

HORN_DUR = 3.5
GOAL_DUR = 5.5
PLAYER_DUR = 8.0
WIN_DUR = 12.0


def find_source(key: str):
    for ext in AUDIO_EXTS:
        p = SRC_DIR / f"{key}{ext}"
        if p.exists():
            return p
    return None


def find_clock():
    for h in CLOCK_HOSTS:
        try:
            with urllib.request.urlopen(f"{h}/api/v1/device", timeout=2) as r:
                if r.status == 200:
                    return h
        except Exception:
            pass
    raise SystemExit("Could not reach joes-clock on local network.")


def build_single(src: Path, out: Path, dur: float, start: float = 0.0):
    fade_out = max(0.2, dur - 0.35)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", str(start), "-t", str(dur), "-i", str(src),
        "-af", f"afade=t=in:st=0:d=0.05,afade=t=out:st={fade_out}:d=0.35,loudnorm=I=-14:TP=-1.5:LRA=11",
        "-ac", "1", "-ar", "44100", "-b:a", "64k", str(out),
    ]
    subprocess.run(cmd, check=True)


def build_concat(parts: list[tuple[Path, float, float]], out: Path):
    """Concatenate [(path, start, dur), ...] with smooth fades into one normalized 64k mono MP3."""
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    filters = []
    labels = []
    for i, (src, start, dur) in enumerate(parts):
        cmd += ["-ss", str(start), "-t", str(dur), "-i", str(src)]
        fo = max(0.1, dur - 0.3)
        filters.append(f"[{i}:a]aformat=sample_rates=44100:channel_layouts=mono,afade=t=in:st=0:d=0.05,afade=t=out:st={fo}:d=0.3[a{i}]")
        labels.append(f"[a{i}]")
    fc = ";".join(filters) + f";{''.join(labels)}concat=n={len(parts)}:v=0:a=1[cat];[cat]loudnorm=I=-14:TP=-1.5:LRA=11[out]"
    cmd += ["-filter_complex", fc, "-map", "[out]", "-ac", "1", "-ar", "44100", "-b:a", "64k", str(out)]
    subprocess.run(cmd, check=True)


def upload_mp3(clock: str, path: Path):
    res = subprocess.run(
        ["curl", "-sS", "-f", "-X", "POST", f"{clock}/api/v1/audio/mp3", "-F", f"file=@{path}"],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Upload failed for {path.name}: {res.stderr or res.stdout}")
    print(f"  Uploaded {path.name:24} ({path.stat().st_size // 1024:3d} KB) -> {res.stdout.strip()}")


def main():
    SRC_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(exist_ok=True)

    horn_src = find_source("horn")
    goal_src = find_source("goal")
    win_src = find_source("win")

    built = []
    loaded_keys = []

    core = MANIFEST.get("core", {})
    h_st = float(core.get("horn", {}).get("start", 0))
    h_dur = float(core.get("horn", {}).get("duration", HORN_DUR))
    g_st = float(core.get("goal", {}).get("start", 0))
    g_dur = float(core.get("goal", {}).get("duration", GOAL_DUR))
    w_st = float(core.get("win", {}).get("start", 0))
    w_dur = float(core.get("win", {}).get("duration", WIN_DUR))

    if horn_src:
        out = OUT_DIR / "ducks_horn.mp3"
        build_single(horn_src, out, h_dur, h_st)
        built.append(out)
        loaded_keys.append("horn")

    if goal_src:
        out = OUT_DIR / "ducks_goal.mp3"
        parts = []
        if horn_src:
            parts.append((horn_src, h_st, h_dur))
        parts.append((goal_src, g_st, max(g_dur, 8.0)))
        build_concat(parts, out)
        built.append(out)
        loaded_keys.append("goal")

    if win_src:
        out = OUT_DIR / "ducks_win.mp3"
        parts = []
        if horn_src:
            parts.append((horn_src, h_st, h_dur))
        parts.append((win_src, w_st, w_dur))
        build_concat(parts, out)
        built.append(out)
        loaded_keys.append("win")

    for key, info in MANIFEST["players"].items():
        psrc = find_source(key)
        if not psrc:
            continue
        p_st = float(info.get("start", 0))
        p_dur = float(info.get("duration", PLAYER_DUR))
        out = OUT_DIR / f"ducks_{key}.mp3"
        parts = []
        if horn_src:
            parts.append((horn_src, h_st, h_dur))
        if goal_src:
            parts.append((goal_src, g_st, g_dur))
        parts.append((psrc, p_st, p_dur))
        build_concat(parts, out)
        built.append(out)
        loaded_keys.append(key)

    if not built:
        print(f"No source audio files found in {SRC_DIR}.")
        print("Drop horn.mp3, goal.mp3, win.mp3, and/or <lastname>.mp3 (e.g. terry.mp3) there and re-run.")
        return

    total_kb = sum(p.stat().st_size for p in built) // 1024
    print(f"Built {len(built)} clip(s) totaling {total_kb} KB. Uploading to joes-clock...")
    clock = find_clock()
    for p in built:
        upload_mp3(clock, p)

    # Update Ducks.ax 'clips' config so Ducks.ax knows every uploaded clip
    # (Preserves existing clips if only uploading a subset)
    mp3s = json.loads(urllib.request.urlopen(f"{clock}/api/v1/audio/mp3", timeout=5).read().decode())
    all_names = [f["name"].removeprefix("ducks_") for f in mp3s.get("files", []) if f.get("name", "").startswith("ducks_")]
    clips_str = ",".join(sorted(set(all_names)))
    print(f"Clock now has Ducks clips: {clips_str} ({mp3s.get('usedBytes',0)//1024} KB / {mp3s.get('totalBytes',0)//1024} KB used)")

    # Store clips list into Ducks app config if supported
    try:
        req = urllib.request.Request(
            f"{clock}/api/v1/apps/Ducks/config",
            data=json.dumps({"clips": clips_str}).encode(),
            headers={"Content-Type": "application/json"},
            method="PATCH",
        )
        urllib.request.urlopen(req, timeout=5)
        print("Synced Ducks.ax clips config.")
    except Exception:
        print(f"Note: set 'Loaded player clips' in Ducks app settings to: {clips_str}")


if __name__ == "__main__":
    main()
