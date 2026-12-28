#!/usr/bin/env python3
"""
Deploy the full Ducks Goal Horn + Spotify Premium Hook Playback automation to Home Assistant.
Run once Spotify integration is added in HA (Settings -> Devices & Services -> Spotify).
"""
import json
import urllib.request
from pathlib import Path

import os
TOKEN = os.environ.get("HA_TOKEN") or ""
if not TOKEN:
    raise SystemExit("Set HA_TOKEN environment variable before running.")
HDR = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
HA = "http://homeassistant.local/api"
CLK_PFX = "9c139ead21b0"
MANIFEST = json.loads((Path(__file__).parent / "manifest.json").read_text())


def get(path):
    return json.loads(urllib.request.urlopen(urllib.request.Request(f"{HA}{path}", headers=HDR), timeout=8).read().decode())


def post(path, obj):
    req = urllib.request.Request(f"{HA}{path}", data=json.dumps(obj).encode(), headers=HDR, method="POST")
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.status, r.read().decode()


def main():
    states = get("/states")
    sp = [s["entity_id"] for s in states if s["entity_id"].startswith("media_player.spotify")]
    if not sp:
        raise SystemExit("No media_player.spotify* entity found yet. Add Spotify in HA first, then re-run.")
    sp_entity = sp[0]
    print("Found Spotify entity:", sp_entity)

    player_map = {k: {"uri": v["spotify_uri"], "start": v["start"], "dur": int(v["duration"])} for k, v in MANIFEST["players"].items()}
    goal_cfg = MANIFEST["core"]["goal"]
    win_cfg = MANIFEST["core"]["win"]

    auto = {
        "id": "ducks_spotify_goal_songs",
        "alias": "Ducks Goal Horn & Spotify Goal Songs",
        "description": "Plays joes-clock goal horn, then Coming For You hook, then scorer's individual song hook (or Hella Good on win) via Spotify Premium",
        "mode": "restart",
        "triggers": [{"trigger": "mqtt", "topic": "ducks/event"}],
        "actions": [
            {
                "variables": {
                    "players": player_map,
                    "scorer": (
                        "{% set g = state_attr('sensor.ducks_feed', 'g') or {} %}"
                        "{% set lg = (g.get('last_goal', '') | default('') | trim) %}"
                        "{% if lg.startswith('ANA ') %}"
                        "{{ lg.split(' ')[1] | lower | trim }}"
                        "{% else %}{% endif %}"
                    ),
                }
            },
            {
                "choose": [
                    {
                        "conditions": [{"condition": "template", "value_template": "{{ trigger.payload == 'goal' }}"}],
                        "sequence": [
                            {"action": "mqtt.publish", "data": {"topic": f"{CLK_PFX}/cmd/audio/play", "payload": '"ducks_horn"'}},
                            {"action": "media_player.select_source", "target": {"entity_id": sp_entity}, "data": {"source": "Bedroom Echo Flex"}, "continue_on_error": True},
                            {"delay": {"seconds": 3}},
                            {"action": "media_player.play_media", "target": {"entity_id": sp_entity}, "data": {"media_content_id": goal_cfg["spotify_uri"], "media_content_type": "music"}, "continue_on_error": True},
                            {"wait_template": "{{ is_state('" + sp_entity + "', 'playing') }}", "timeout": {"seconds": 4}, "continue_on_timeout": True},
                            *(
                                [
                                    {"delay": {"milliseconds": 800}},
                                    {"action": "media_player.media_seek", "target": {"entity_id": sp_entity}, "data": {"seek_position": goal_cfg["start"]}, "continue_on_error": True},
                                ]
                                if goal_cfg["start"] > 0
                                else []
                            ),
                            {"delay": {"seconds": int(goal_cfg["duration"])}},
                            {
                                "variables": {
                                    "scorer": (
                                        "{% set g = state_attr('sensor.ducks_feed', 'g') or {} %}"
                                        "{% set lg = (g.get('last_goal', '') | default('') | trim) %}"
                                        "{% if lg.startswith('ANA ') %}"
                                        "{{ lg.split(' ')[1] | lower | trim }}"
                                        "{% else %}{% endif %}"
                                    ),
                                }
                            },
                            {
                                "if": [{"condition": "template", "value_template": "{{ scorer in players }}"}],
                                "then": [
                                    {"action": "media_player.play_media", "target": {"entity_id": sp_entity}, "data": {"media_content_id": "{{ players[scorer].uri }}", "media_content_type": "music"}, "continue_on_error": True},
                                    {"delay": {"milliseconds": 1500}},
                                    {"action": "media_player.media_seek", "target": {"entity_id": sp_entity}, "data": {"seek_position": "{{ players[scorer].start }}"}, "continue_on_error": True},
                                    {"delay": {"seconds": "{{ players[scorer].dur }}"}},
                                ],
                            },
                            {"action": "media_player.media_pause", "target": {"entity_id": sp_entity}, "continue_on_error": True},
                        ],
                    },
                    {
                        "conditions": [{"condition": "template", "value_template": "{{ trigger.payload == 'win' }}"}],
                        "sequence": [
                            {"action": "mqtt.publish", "data": {"topic": f"{CLK_PFX}/cmd/audio/play", "payload": '"ducks_horn"'}},
                            {"action": "media_player.select_source", "target": {"entity_id": sp_entity}, "data": {"source": "Bedroom Echo Flex"}, "continue_on_error": True},
                            {"delay": {"seconds": 3}},
                            {"action": "media_player.play_media", "target": {"entity_id": sp_entity}, "data": {"media_content_id": win_cfg["spotify_uri"], "media_content_type": "music"}, "continue_on_error": True},
                            {"wait_template": "{{ is_state('" + sp_entity + "', 'playing') }}", "timeout": {"seconds": 4}, "continue_on_timeout": True},
                            {"delay": {"milliseconds": 800}},
                            {"action": "media_player.media_seek", "target": {"entity_id": sp_entity}, "data": {"seek_position": win_cfg["start"]}, "continue_on_error": True},
                            {"delay": {"seconds": int(win_cfg["duration"])}},
                            {"action": "media_player.media_pause", "target": {"entity_id": sp_entity}, "continue_on_error": True},
                        ],
                    },
                ]
            },
        ],
    }

    print("Saved automation:", post("/config/automation/config/ducks_spotify_goal_songs", auto))
    print("Reloaded:", post("/services/automation/reload", {}))


if __name__ == "__main__":
    main()
