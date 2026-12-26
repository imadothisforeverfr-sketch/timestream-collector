"""Your own rank and ranked points, read off the screen the game shows after a ranked match.

Allowed input only: the pixels of the game window, read with Windows' own OCR. YOURS ONLY, by these rules:
- it is read only in the RANK_SEC after your own Competitive scoreboard, never in the lobby, in a match or on a scoreboard;
- it needs the points you just won or lost ("+23") on the same screen, with the sign of your result. Nobody else's
  career page or player card shows that;
- a screen with several different ranks is left alone, except two neighbours (you went up or down a division).

The place of these words on the screen isn't measured: nobody had a picture of it when this was written (2026-12-24).
So nothing here depends on a place. trace() keeps the rank words and short numbers that were up, with where they stood and never
anything else, so that one real ranked match is enough to check or correct this.

The points count up on the screen, so the last value that stood still is the one that counts (RankWatch).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .. import baseline
from .parse import Word, _lines

TIERS = ("BRONZE", "SILVER", "GOLD", "PLATINUM", "DIAMOND", "GRANDMASTER", "CELESTIAL")      # three divisions each: III, II, I
TOP = {"ETERNITY": 22, "ONEABOVEALL": 23}                                                      # no divisions
RANK_SEC = 90.0       # how long after the scoreboard the rank screen is looked for
MAX_DELTA = 200
KEEP = 60             # readings kept in state/rank.json
TRACE_FRAMES = 40
_TIER = re.compile(r"(?<![A-Z])(" + "|".join(TIERS) + r")\s*([IL1|!]{1,3}|[23])(?![A-Z0-9])")
_TOP = re.compile(r"(?<![A-Z])(ETERNITY|ONE\s*ABOVE\s*ALL)(?![A-Z])")
_DELTA = re.compile(r"(?<![\w.,/])([+\-\u2212\u2013])\s?(\d{1,3})(?![\d.,%/])")
_OF = re.compile(r"(?<![\d.,])(\d{1,3})\s*/\s*100(?!\d)")
_WORDS = {*TIERS, "ETERNITY", "ONE", "ABOVE", "ALL", "RANK", "RANKED", "POINT", "POINTS", "COMPETITIVE", "PERFORMANCE", "BONUS", "CHRONO",
          "SHIELD", "VICTORY", "DEFEAT", "WIN", "LOSS", "PROMOTED", "PROMOTION", "DEMOTED", "PLACEMENT", "PLACEMENTS", "SEASON", "I", "II", "III"}
_NUM = re.compile(r"[+\-\u2212\u2013]?\d{1,4}(/\d{1,4})?")


def level_name(level: int) -> str:
    if level > 21:
        return "Eternity" if level == 22 else "One Above All"
    return f"{TIERS[(level - 1) // 3].capitalize()} {('III', 'II', 'I')[(level - 1) % 3]}"


def total(level: int, points: int | None) -> int | None:
    """The running total rivalstracker and Timestream's rank chart use: 3000 + 100 per division + the points in it.
    Checked on 14 seasons of the user's own page. Not known above Celestial I, so it stays open there."""
    return 3000 + 100 * (level - 1) + points if points is not None and level <= 21 and 0 <= points <= 100 else None


def _words(words: list) -> list[Word]:
    return [w if isinstance(w, Word) else Word.of(w) for w in words]


def read_rank(words: list, result: str | None = None) -> dict | None:
    """{level, name, points or None, delta, score or None}, or None when this isn't clearly your rank after a match."""
    lines = [" ".join(w.text for w in ln).upper() for ln in _lines(_words(words))]
    text = " \n ".join(lines)
    levels = set()
    for m in _TIER.finditer(text):
        div = {"2": 2, "3": 3}.get(m.group(2)) or len(m.group(2))
        levels.add(TIERS.index(m.group(1)) * 3 + 4 - div)
    levels |= {TOP[re.sub(r"\s", "", m.group(1))] for m in _TOP.finditer(text)}
    deltas = {(1 if m.group(1) == "+" else -1) * int(m.group(2)) for m in _DELTA.finditer(text)}
    if result == "win":
        deltas = {d for d in deltas if d > 0}
    elif result == "loss":
        deltas = {d for d in deltas if d <= 0}
    if not levels or not deltas or len(levels) > 2 or max(levels) - min(levels) > 1:
        return None
    # the parts of the change can be listed next to it (performance bonus): the largest one is the whole
    delta = max(deltas, key=abs)
    if abs(delta) > MAX_DELTA:
        return None
    level = min(levels) if result == "loss" else max(levels)
    pts = {int(m.group(1)) for m in _OF.finditer(text) if int(m.group(1)) <= 100}
    points = pts.pop() if len(pts) == 1 else None
    return {"level": level, "name": level_name(level), "points": points, "delta": delta, "score": total(level, points)}


def trace(words: list, width: int, height: int) -> list[list]:
    """[text, x, y] of the rank words and short numbers on this screen (places as shares of it); [] when no rank word is up.
    A closed list: any other word, so any name, is left out."""
    ws = _words(words)
    up = [(re.sub(r"[^A-Z0-9+\-\u2212\u2013/]", "", w.text.upper()), w) for w in ws]
    if not any(t in TIERS or t in ("ETERNITY", "RANK", "RANKED") for t, _w in up):
        return []
    return [[t, round(w.cx / max(1, width), 3), round(w.cy / max(1, height), 3)] for t, w in up if t in _WORDS or _NUM.fullmatch(t)][:60]


class RankWatch:
    """After one of your ranked matches: looks for the rank screen until the time is up, and keeps the last reading that stood still."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)
        self.on: dict | None = None

    def start(self, now: float, ended: float, result: str | None, match_id: str | None) -> None:
        self.on = {"at": now, "ended": ended, "result": result, "id": match_id, "last": None, "best": None, "seen": [], "sig": None}

    def active(self, now: float) -> bool:
        return self.on is not None and 0 <= now - self.on["at"] <= RANK_SEC

    def feed(self, now: float, words: list, width: int, height: int) -> dict | None:
        """One screen; the reading when it just stood still for a second look (and differs from the one before)."""
        o = self.on
        if o is None:
            return None
        t = trace(words, width, height)
        if t and t != o["sig"] and len(o["seen"]) < TRACE_FRAMES:
            o["sig"] = t
            o["seen"].append({"s": round(now - o["at"], 1), "w": t})
        r = read_rank(words, o["result"])
        same, o["last"] = r is not None and r == o["last"], r
        if not same or r == o["best"] or o["best"] and o["best"]["points"] is not None and r["points"] is None:
            return None
        o["best"] = r
        self._save(r, o)
        return r

    def stop(self) -> None:
        """The time is up, or the next match is on."""
        o, self.on = self.on, None
        if o and o["seen"]:
            self._write("rank_seen.json", {"v": 1, "ended": round(o["ended"]), "result": o["result"], "read": o["best"], "screens": o["seen"]})

    def _save(self, r: dict, o: dict) -> None:
        try:
            old = json.loads((self.dir / "rank.json").read_text(encoding="utf-8"))["readings"]
            old = [x for x in old if isinstance(x, dict)]
        except (OSError, ValueError, KeyError, TypeError):
            old = []
        row = {"t": round(o["ended"]), "matchId": o["id"], "result": o["result"], **r}
        before = baseline.last_total(baseline.load(self.dir), [x for x in old if x.get("t") != row["t"]])
        if before is not None and r["score"] is not None:      # does it follow from the last total? False can also mean games played without the collector
            row["fits"] = abs(before + r["delta"] - r["score"]) <= 2
        self._write("rank.json", {"v": 1, "readings": ([x for x in old if x.get("t") != row["t"]] + [row])[-KEEP:]})

    def _write(self, name: str, doc: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / (name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        os.replace(tmp, self.dir / name)
