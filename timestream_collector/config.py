"""Settings from collector.json (next to collector.py, never committed: it can hold your in-game name)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS: dict = {
    # which validator the inbox has: "timestream-2.0.1" (default) or "confirmed" (uses the lists below)
    "contract": {"profile": "timestream-2.0.1", "modes": None, "kinds": None,
                 "grind_mode": "18v18", "ocr_kind": "ocr"},
    # optional: your own player ID, only to CHECK files in imports\ (it is never written anywhere)
    "own_uid": "",
    "local_cv": {"my_name": "", "default_hero": None, "window_title": "Marvel Rivals",
                 "interval_sec": 2.0, "clear_frames": 3, "cooldown_sec": 20.0},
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
