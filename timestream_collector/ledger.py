"""What this collector already sent, so the same match is never sent twice, from any source.

- Keys: the game's matchId and replayId (forever), and for screen reads a fingerprint of your stat line
  (hero, result, K/D/A, damage, healing, blocked) for 3 hours.
- Cross-source: every sent match is also kept as a short record (source, end time, hero, result, K/D/A,
  needsReview) so an API, hand or screen copy of the SAME match is recognised even without a shared ID:
  same result, end times within match_window_sec, and the same hero and K/D/A wherever both sides know them.
Kept in state\\sent.json: no names, no player IDs.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path

from . import contract

SIG_TTL = 3 * 3600
RECORD_TTL = 14 * 24 * 3600
TRUST = {"api": 3, "manual": 2, "ocr": 1}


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


def source_of(doc: dict) -> str:
    s = doc.get("source") or {}
    if s.get("method") in TRUST:
        return s["method"]
    return "manual" if s.get("kind") == "manual" else "ocr" if s.get("kind") in ("screen-capture", "ocr") else "api" if s.get("method") == "api" else "manual"


def record(doc: dict) -> dict:
    """The short, ID-free summary used to recognise the same match from another source."""
    m, me = doc.get("match") or {}, doc.get("me") or {}
    try:
        end = datetime.fromisoformat(m["endedAt"]).timestamp()
    except (KeyError, TypeError, ValueError):
        end = None
    return {"source": source_of(doc), "needsReview": bool((doc.get("source") or {}).get("needs_review")),
            "end": end, "hero": (me.get("heroIds") or [None])[0], "result": m.get("result"),
            "kda": [me.get("kills"), me.get("deaths"), me.get("assists")],
            "matchId": m.get("matchId"), "replayId": m.get("replayId"), "dur": m.get("durationSec"),
            "map": m.get("map"), "mode": m.get("mode"), "modeName": m.get("modeName"),
            **({"added": added} if (added := [k for k in contract.EXTRA_ME if me.get(k)]) else {})}


def same_match(a: dict, b: dict, window: float = 900.0) -> bool:
    if a.get("matchId") and a.get("matchId") == b.get("matchId"):
        return True
    if a.get("replayId") and a.get("replayId") == b.get("replayId"):
        return True
    if a.get("end") is None or b.get("end") is None or abs(a["end"] - b["end"]) > window:
        return False
    if a.get("result") and b.get("result") and a["result"] != b["result"]:
        return False
    if a.get("hero") and b.get("hero") and a["hero"] != b["hero"]:
        return False
    known = [(x, y) for x, y in zip(a.get("kda") or [], b.get("kda") or []) if x is not None and y is not None]
    return bool(known) and all(x == y for x, y in known)   # at least one of K/D/A must agree


def draft_record(d: dict) -> dict:
    """A state\\drafts\\ file (imports format) as a record."""
    try:
        end = datetime.fromisoformat(d["endedAt"]).timestamp()
    except (KeyError, TypeError, ValueError):
        end = None
    return {"source": "ocr", "needsReview": True, "end": end, "hero": d.get("heroId"), "result": d.get("result"),
            "kda": [d.get("kills"), d.get("deaths"), d.get("assists")], "matchId": d.get("matchId"),
            "replayId": d.get("replayId")}


class Ledger:
    def __init__(self, folder: Path, window: float = 900.0):
        self.path = Path(folder) / "sent.json"
        self.window = window
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if raw and "keys" not in raw:      # v0.2.0 file: only keys
            raw = {"keys": raw, "records": []}
        self.data: dict[str, float] = raw.get("keys", {})
        self.records: list[dict] = raw.get("records", [])

    def seen(self, doc: dict, now: float | None = None) -> str | None:
        now = now or time.time()
        for k, forever in keys(doc):
            t = self.data.get(k)
            if t is not None and (forever or now - t < SIG_TTL):
                return k
        rec = record(doc)
        r = self.find(rec, other_than=rec["source"])   # same source is covered by the keys above
        return f"same:{r['source']}" if r else None

    def find(self, rec: dict, other_than: str | None = None) -> dict | None:
        return next((r for r in reversed(self.records)
                     if r.get("source") != other_than and same_match(rec, r, self.window)), None)

    def lacks_code(self, doc: dict) -> dict | None:
        """The match this document only adds the replay code to: sent before without one."""
        code, mid = (doc.get("match") or {}).get("replayId"), (doc.get("match") or {}).get("matchId")
        if not code or f"replay:{code}" in self.data:
            return None
        rec = record(doc)
        return next((r for r in reversed(self.records) if not r.get("replayId") and (
            r.get("matchId") == mid if mid and r.get("matchId") else r.get("end") == rec["end"] and r.get("kda") == rec["kda"])), None)

    def for_code(self, code: str, kda: list, result: str | None = None, dur: float | None = None) -> dict | None:
        """The one sent match with this line and no replay code yet; None when there is none, or more than one it could be."""
        if f"replay:{code}" in self.data or None in kda or len(kda) != 3:
            return None
        hit = [r for r in self.records if not r.get("replayId") and r.get("end") and r.get("hero") and r.get("kda") == list(kda)
               and not (result and r.get("result") and r["result"] != result) and not (dur and r.get("dur") and abs(r["dur"] - dur) > 5)]
        return hit[0] if len({(r.get("matchId"), r["end"]) for r in hit}) == 1 else None

    def add(self, doc: dict, now: float | None = None, service: list | None = None) -> None:
        now = now or time.time()
        old = self.lacks_code(doc)
        for k, _ in keys(doc):
            self.data[k] = now
        if old is not None:
            old["replayId"] = doc["match"]["replayId"]
        else:
            self.records.append({**record(doc), "at": now, **({"service": list(service)} if service else {})})
        self.data = {k: t for k, t in self.data.items() if not k.startswith("sig:") or now - t < SIG_TTL}
        self.records = [r for r in self.records if now - r.get("at", now) < RECORD_TTL]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"keys": self.data, "records": self.records}, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
