"""What this collector already sent, so the same match is never sent twice.

Keys: the game's matchId and replayId (forever), and for screen reads a fingerprint of your stat line
(hero, result, K/D/A, damage, healing, blocked) for 3 hours. Kept in state\\sent.json: no names, no IDs
of anyone but the match.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

SIG_TTL = 3 * 3600


def keys(doc: dict) -> list[tuple[str, bool]]:
    """[(key, forever)] for a document."""
    m, me = doc.get("match") or {}, doc.get("me") or {}
    out = []
    if m.get("matchId"):
        out.append((f"match:{m['matchId']}", True))
    if m.get("replayId"):
        out.append((f"replay:{m['replayId']}", True))
    if (doc.get("source") or {}).get("method") == "ocr":
        parts = [m.get("result"), m.get("mode"), m.get("modeName"), *(me.get("heroIds") or [])]
        parts += [me.get(k) for k in ("kills", "deaths", "assists", "damageDealt", "healingGiven", "damageBlocked")]
        out.append(("sig:" + hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:16], False))
    return out


class Ledger:
    def __init__(self, folder: Path):
        self.path = Path(folder) / "sent.json"
        try:
            self.data: dict[str, float] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def seen(self, doc: dict, now: float | None = None) -> str | None:
        now = now or time.time()
        for k, forever in keys(doc):
            t = self.data.get(k)
            if t is not None and (forever or now - t < SIG_TTL):
                return k
        return None

    def add(self, doc: dict, now: float | None = None) -> None:
        now = now or time.time()
        for k, _ in keys(doc):
            self.data[k] = now
        self.data = {k: t for k, t in self.data.items() if not k.startswith("sig:") or now - t < SIG_TTL}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
