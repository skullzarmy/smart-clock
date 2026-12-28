#!/usr/bin/env python3
"""Publish HAL 9000 lifecycle state to HA MQTT (for wyoming-satellite event hooks)."""
import json
import os
import sys
import urllib.request

HA_URL = os.environ.get("HA_URL", "http://homeassistant.local/api")
HA_TOKEN = os.environ.get("HA_TOKEN", "")


def main():
    if len(sys.argv) < 2 or not HA_TOKEN:
        return
    state = sys.argv[1].strip().lower()
    req = urllib.request.Request(
        f"{HA_URL}/services/mqtt/publish",
        data=json.dumps({"topic": "hal/state", "payload": state}).encode(),
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=4):
            pass
    except Exception:
        pass


if __name__ == "__main__":
    main()
