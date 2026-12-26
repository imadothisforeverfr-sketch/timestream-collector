"""Settings from collector.json (next to collector.py, never committed: it can hold your in-game name)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS: dict = {
    # false: nothing reaches Timestream. Finished files go to state\\held\\ instead, to look at first
    "send": True,
    # which validator the inbox has: "timestream-2.0.1" (default, any build) or "confirmed" (the 2026-12-18
    # contract: 18v18, ocr, external_adapter). modes / kinds = None uses the confirmed lists built into contract.py
    "contract": {"profile": "timestream-2.0.1", "modes": None, "kinds": None,
                 "grind_mode": "18v18", "ocr_kind": "ocr", "api_kind": "external_adapter"},
    # optional: your own player ID, only to CHECK files in imports\ (it is never written anywhere)
    "own_uid": "",
    "local_cv": {"my_name": "", "default_hero": None, "window_title": "Marvel Rivals",
                 # a poll costs ~20 ms mid-match (top-band OCR), so 1 s is cheap; 0.25 s once the end banner shows
                 "interval_sec": 1.0, "fast_interval_sec": 0.25, "clear_frames": 3, "cooldown_sec": 20.0,
                 "triage_band": [0.0, 0.0, 1.0, 0.4], "full_ocr_every": 15,
                 # 2.0.2 in-match events (kill feed, ult ring, minimap, proficiency screen): off until checked live
                 "live": {"enabled": False}},
    # opt-in MarvelRivalsAPI.com lookups of YOUR post-match history (needs api_key + own_uid)
    "external": {"enabled": False, "api_key": "", "base_url": "https://marvelrivalsapi.com",
                 "season": None, "page": 1, "limit": 20, "skip": None, "game_mode": None, "timestamp": None,
                 "timeout_sec": 10.0, "cache_ttl_sec": 300.0, "min_interval_sec": 120.0, "backfill_hours": 6.0,
                 # game_mode_id / match_map_id -> names; the API docs don't list them, so unknown ids stay "Other"
                 "game_modes": {}, "maps": {}},
    # opt-in: facts added to a match just before it is sent (enrich.py). abilities = which ability made your final hits
    # and got you, off the kill feed (needs local_cv.live); replay_files = your own saved replay file, when there is one
    "enrich": {"enabled": False, "abilities": True, "replay_files": True, "replay_folder": None},
    # opt-in: your numbers of a match from a replay service, asked by replay ID (adapters/replay_service_adapter.py).
    # No service is built in: without an address and a key nothing is asked
    "replay_service": {"enabled": False, "url": "", "api_key": "", "timeout_sec": 3.0},
    # cascade: how long a screen read waits for the API / a hand entry of the same match before it is sent
    "router": {"ocr_grace_sec": 240.0, "ocr_direct_modes": ["18v18"], "match_window_sec": 900.0},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(out.get(k), dict) and isinstance(v, dict) else v
    return out


def load(path: Path | None = None) -> dict:
    p = Path(path) if path else ROOT / "collector.json"
    if not p.exists():
        return copy.deepcopy(DEFAULTS)
    try:
        return _merge(DEFAULTS, json.loads(p.read_text(encoding="utf-8-sig")))
    except ValueError as ex:
        raise ValueError(f"{p.name} isn't valid JSON: {ex}") from None
