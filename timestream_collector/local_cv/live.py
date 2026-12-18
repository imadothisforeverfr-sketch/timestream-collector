"""In-match reading for the 2.0.2 contract: kill feed, ult ring, minimap and the proficiency screen.

Same allowed input as the scoreboard reader: the pixels of the game window as drawn on your screen, read with
Windows' own OCR. Never game files, memory, logs or process internals. OWN PLAYER ONLY:
- kill feed: only rows that show YOUR name become events (a kill you made, or your death), with hero IDs only.
  Other rows are counted per team for fight windows and nothing else; no name ever leaves this module.
- ult ring: your own charge ring (bottom centre) -> ult ready / used.
- minimap: your own arrow -> pos {x, y, space: "minimap"}, normalized inside the minimap crop.
- proficiency screen: your own hero's level and points -> proficiency[].

Everything here is pure (frames and OCR words in, events out) so it can be tested without the game. The screen
regions below are first guesses from the game's usual HUD at 16:9 and MUST be checked on a real frame
(collector.json "local_cv.live" overrides each one). See HANDOFF.md "local_cv live events: what's missing".
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from statistics import median

from .. import contract
from .parse import Word, _lines, _name_match, find_hero, norm

# fractions of the game window: (x0, y0, x1, y1); ULT_RING = (centre x, centre y, radius as a fraction of height)
DEFAULTS = {
    "enabled": False,                       # off until the regions are checked on a real frame
    "killfeed_roi": [0.70, 0.06, 0.995, 0.34],
    "ult_ring": [0.5, 0.895, 0.032],
    "minimap_roi": [0.012, 0.025, 0.175, 0.31],
    "arrow_rgb": [255, 214, 64],            # your own arrow's colour on the minimap (guess: check it)
    "arrow_tol": 60,
    "ally_rgb": [70, 150, 255],             # kill-feed row tint when your team got the kill (guess)
    "enemy_rgb": [235, 60, 60],             # ... when the enemy team did (guess)
    "ult_ready_fill": 0.92,                 # share of the ring lit = ready
    "ult_used_fill": 0.2,                   # ready, then this low = used
    "ult_lit_min": 170,                     # a ring sample brighter than this (max of R, G, B) counts as lit
    "fight_gap_sec": 20.0,                  # Timestream's own gap: 20 s without a kill = a new fight
    "feed_memory_sec": 8.0,                 # a kill-feed row seen again within this is the same row
    "pos_max_age_sec": 3.0,                 # a minimap reading this old or newer is "your position" at an event
    "name_match": 0.75,
}


def roi_box(roi, width: int, height: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = roi
    return int(x0 * width), int(y0 * height), max(int(x0 * width) + 1, int(x1 * width)), max(int(y0 * height) + 1, int(y1 * height))


def _rgb_at(frame, x: int, y: int) -> tuple[int, int, int]:
    x = min(frame.width - 1, max(0, x))
    y = min(frame.height - 1, max(0, y))
    i = (y * frame.width + x) * 4
    b, g, r = frame.bgra[i], frame.bgra[i + 1], frame.bgra[i + 2]
    return r, g, b


def _close(a, b, tol: float) -> bool:
    return math.dist(a, b) <= tol


# ------------------------------------------------------------------ ult ring

def ult_fill(frame, ring=DEFAULTS["ult_ring"], lit_min: int = DEFAULTS["ult_lit_min"], samples: int = 48) -> float:
    """Share (0..1) of points on the ult ring that are lit."""
    cx, cy, r = ring[0] * frame.width, ring[1] * frame.height, ring[2] * frame.height
    lit = 0
    for i in range(samples):
        a = 2 * math.pi * i / samples
        if max(_rgb_at(frame, int(cx + r * math.cos(a)), int(cy + r * math.sin(a)))) >= lit_min:
            lit += 1
    return lit / samples


# ------------------------------------------------------------------ minimap

def arrow_pos(frame, roi=DEFAULTS["minimap_roi"], rgb=DEFAULTS["arrow_rgb"], tol: float = DEFAULTS["arrow_tol"],
              step: int = 2, min_px: int = 4) -> dict | None:
    """Centroid of your arrow's colour inside the minimap crop, normalized to that crop (0..1), or None."""
    x0, y0, x1, y1 = roi_box(roi, frame.width, frame.height)
    xs, ys = [], []
    for y in range(y0, y1, step):
        for x in range(x0, x1, step):
            if _close(_rgb_at(frame, x, y), rgb, tol):
                xs.append(x)
                ys.append(y)
    if len(xs) < min_px:
        return None
    fx = (sum(xs) / len(xs) - x0) / max(1, x1 - x0)
    fy = (sum(ys) / len(ys) - y0) / max(1, y1 - y0)
    return {"x": round(min(1.0, max(0.0, fx)), 4), "y": round(min(1.0, max(0.0, fy)), 4), "space": "minimap"}


# ------------------------------------------------------------------ kill feed

@dataclass
class FeedRow:
    sig: str                       # a hash of the row's text: tells rows apart across frames, holds no name
    mine: str | None               # "kill" (you are the killer), "death" (you are the victim) or None
    side: str | None               # "ally" / "enemy": whose team got the kill, from the row's tint
    other_hero: str | None         # hero ID of the other player in a row naming you (portrait match), else None


class PortraitMatcher:
    """Matches a kill-feed portrait to a hero ID by comparing it, shrunk to size x size grey, with templates.

    Templates are YOUR captures of the game's own portraits (state\\portraits\\<heroId>.png); none ship with this
    tool. With no templates every hero stays None (Timestream then counts the kill / death without a hero)."""

    def __init__(self, templates: dict[str, list[float]] | None = None, size: int = 12, max_diff: float = 28.0):
        self.templates, self.size, self.max_diff = dict(templates or {}), size, max_diff

    def vector(self, frame, box: tuple[int, int, int, int]) -> list[float]:
        x0, y0, x1, y1 = box
        out = []
        for j in range(self.size):
            for i in range(self.size):
                r, g, b = _rgb_at(frame, int(x0 + (i + 0.5) * (x1 - x0) / self.size), int(y0 + (j + 0.5) * (y1 - y0) / self.size))
                out.append(0.299 * r + 0.587 * g + 0.114 * b)
        return out

    def add(self, hero_id: str, frame, box) -> None:
        if contract.is_hero_id(hero_id):
            self.templates[hero_id] = self.vector(frame, box)

    def match(self, frame, box) -> str | None:
        if not self.templates:
            return None
        v = self.vector(frame, box)
        best, diff = None, float("inf")
        for hid, t in self.templates.items():
            d = sum(abs(a - b) for a, b in zip(v, t)) / len(t)
            if d < diff:
                best, diff = hid, d
        return best if diff <= self.max_diff else None


def _groups(line: list[Word]) -> list[list[Word]]:
    """Split a kill-feed line into name groups at the widest gap (where the weapon / ability icon sits)."""
    if len(line) < 2:
        return [line]
    gaps = [(line[i + 1].x - (line[i].x + line[i].w), i) for i in range(len(line) - 1)]
    g, i = max(gaps)
    if g < (median(w.h for w in line) or 1) * 0.8:
        return [line]
    return [line[: i + 1], line[i + 1:]]


def _side(frame, box, ally_rgb, enemy_rgb) -> str | None:
    x0, y0, x1, y1 = box
    px = [_rgb_at(frame, int(x0 + (x1 - x0) * fx), int(y0 + (y1 - y0) * fy))
          for fx in (0.1, 0.3, 0.5, 0.7, 0.9) for fy in (0.15, 0.85)]
    da = sum(math.dist(p, ally_rgb) for p in px) / len(px)
    de = sum(math.dist(p, enemy_rgb) for p in px) / len(px)
    if min(da, de) > 140 or abs(da - de) < 25:
        return None
    return "ally" if da < de else "enemy"


def read_feed(words: list, my_name: str, frame=None, offset: tuple[int, int] = (0, 0), portraits: PortraitMatcher | None = None,
              cfg: dict | None = None) -> list[FeedRow]:
    """Kill-feed rows from OCR words of the kill-feed crop. `offset` = the crop's top-left in `frame` pixels.

    A row naming you on the left = a kill you made; on the right = your death. The other player's portrait sits
    just left of their name group and is matched to a hero ID; their name is never kept."""
    c = {**DEFAULTS, **(cfg or {})}
    ws = [w if isinstance(w, Word) else Word.of(w) for w in words]
    rows = []
    for line in _lines(ws):
        text = norm("".join(w.text for w in line))
        if len(text) < 3:
            continue
        sig = hashlib.sha1(text.encode()).hexdigest()[:16]
        groups = _groups(line)
        mine = other = None
        if my_name and len(groups) == 2:
            left, right = (_name_match(g, my_name) for g in groups)
            if max(left, right) >= c["name_match"] and abs(left - right) > 0.1:
                mine, other = ("kill", groups[1]) if left > right else ("death", groups[0])
        side = hero = None
        if frame is not None:
            ox, oy = offset
            x0 = min(w.x for w in line) + ox
            y0 = min(w.y for w in line) + oy
            x1 = max(w.x + w.w for w in line) + ox
            y1 = max(w.y + w.h for w in line) + oy
            h = y1 - y0
            side = _side(frame, (int(x0 - h * 2), int(y0 - h * 0.3), int(x1), int(y1 + h * 0.3)), c["ally_rgb"], c["enemy_rgb"])
            if other is not None and portraits is not None:
                gx = min(w.x for w in other) + ox
                box = (int(gx - h * 1.9), int(y0 - h * 0.45), int(gx - h * 0.2), int(y1 + h * 0.45))
                hero = portraits.match(frame, box)
        rows.append(FeedRow(sig, mine, side, hero))
    return rows


# ------------------------------------------------------------------ proficiency screen

LV_RE = re.compile(r"\b(?:LV|LVL|LEVEL)\s*\.?\s*(\d{1,3})\b", re.I)
PTS_RE = re.compile(r"(\d{1,5})\s*[/⁄]\s*(\d{2,5})")


def parse_proficiency(words: list, level_xp: list[int] | None = None) -> list[dict]:
    """Your hero's proficiency screen -> [{heroId, level, points, pointsToNext}] (one row) or [].

    Same reading as Timestream's own screenshot reader ("LV 21 ... 1,153 / 1,600"): when `level_xp` (the points
    per level of each tier) is given, the "of" number must be one of them, so other "a / b" numbers aren't taken."""
    ws = [w if isinstance(w, Word) else Word.of(w) for w in words]
    text = " ".join(w.text for w in ws)
    if "PROFICIENCY" not in norm(text):
        return []
    hero = find_hero(text)
    lv = LV_RE.search(text)
    if not hero or not lv:
        return []
    t = re.sub(r"(\d)[,.](\d{3})\b", r"\1\2", text)
    points = to_next = None
    for m in PTS_RE.finditer(t):
        a, b = int(m.group(1)), int(m.group(2))
        if a < b and (b in level_xp if level_xp else 50 <= b <= 20000):
            points, to_next = a, b - a
            break
    rows, _ = contract.clean_proficiency([{"heroId": hero["id"], "level": int(lv.group(1)), "points": points, "pointsToNext": to_next}])
    return rows


# ------------------------------------------------------------------ the match tracker

@dataclass
class LiveTracker:
    """Feed it one frame (and the kill-feed crop's OCR words) per poll during a match; ask for events at the end."""
    my_name: str = ""
    cfg: dict = field(default_factory=dict)
    portraits: PortraitMatcher | None = None
    start: float | None = None
    _seen: dict = field(default_factory=dict)          # row sig -> last time seen
    _mine: list = field(default_factory=list)          # (t, "kill"/"death", other hero)
    _team: list = field(default_factory=list)          # (t, "ally"/"enemy")
    _ult: list = field(default_factory=list)           # (t, "ready"/"used")
    _ult_ready: bool = False
    _ult_hi: int = 0
    _pos: list = field(default_factory=list)           # (t, pos)
    proficiency: list = field(default_factory=list)

    def __post_init__(self):
        self.c = {**DEFAULTS, **(self.cfg or {})}

    def reset(self) -> None:
        keep = self.proficiency
        self.__init__(self.my_name, self.cfg, self.portraits)
        self.proficiency = keep

    def feed(self, t: float, frame=None, feed_words: list | None = None, feed_offset: tuple[int, int] = (0, 0)) -> None:
        if self.start is None:
            self.start = t
        if feed_words:
            for r in read_feed(feed_words, self.my_name, frame, feed_offset, self.portraits, self.c):
                last = self._seen.get(r.sig)
                self._seen[r.sig] = t
                if last is not None and t - last <= self.c["feed_memory_sec"]:
                    continue                                # the same row, still on screen
                if r.mine:
                    self._mine.append((t, r.mine, r.other_hero))
                if r.side:
                    self._team.append((t, r.side))
            self._seen = {s: v for s, v in self._seen.items() if t - v <= self.c["feed_memory_sec"] * 3}
        if frame is not None:
            fill = ult_fill(frame, self.c["ult_ring"], self.c["ult_lit_min"])
            if fill >= self.c["ult_ready_fill"]:
                self._ult_hi += 1
                if self._ult_hi >= 2 and not self._ult_ready:    # two frames in a row: not a flash
                    self._ult_ready = True
                    self._ult.append((t, "ready"))
            else:
                self._ult_hi = 0
                if self._ult_ready and fill <= self.c["ult_used_fill"]:
                    self._ult_ready = False
                    self._ult.append((t, "used"))
            p = arrow_pos(frame, self.c["minimap_roi"], self.c["arrow_rgb"], self.c["arrow_tol"])
            if p:
                self._pos.append((t, p))

    def add_proficiency(self, words: list, level_xp: list[int] | None = None) -> list[dict]:
        rows = parse_proficiency(words, level_xp)
        for r in rows:   # one row per hero: the newest reading wins
            self.proficiency = [x for x in self.proficiency if x["heroId"] != r["heroId"]] + [r]
        return rows

    def take_proficiency(self) -> list[dict]:
        rows, self.proficiency = self.proficiency, []
        return rows

    def _positions_usable(self) -> bool:
        """A minimap that follows you keeps your arrow in the middle: those readings say nothing, so none are sent."""
        if len(self._pos) < 3:
            return bool(self._pos)
        return any(math.dist((p["x"], p["y"]), (0.5, 0.5)) > 0.06 for _t, p in self._pos)

    def _pos_at(self, t: float, usable: bool) -> dict | None:
        if not usable:
            return None
        best = None
        for pt, p in self._pos:
            if pt <= t + 0.5 and t - pt <= self.c["pos_max_age_sec"]:
                best = p
        return dict(best) if best else None

    def events(self, end: float | None = None, duration: float | None = None) -> list[dict]:
        """Contract events, `at` in seconds from match start (end - duration when both are known, else the first frame)."""
        if self.start is None:
            return []
        t0 = (end - duration) if (end is not None and duration) else self.start
        rel = lambda t: max(0.0, t - t0)   # noqa: E731
        usable = self._positions_usable()
        out = []
        for t, kind, hero in self._mine:
            pos = self._pos_at(t, usable)
            out.append(contract.kill_event(rel(t), hero, pos) if kind == "kill" else contract.death_event(rel(t), hero, None, pos))
        for t, state in self._ult:
            e = {"at": round(rel(t), 1), "type": "ult", "data": {"state": state}}
            p = self._pos_at(t, usable)
            if p:
                e["pos"] = p
            out.append(e)
        out += self.fights(rel)
        out.sort(key=lambda e: (e["at"], e["type"] != "fight"))
        return out[:500]

    def fights(self, rel=lambda t: t) -> list[dict]:
        """Team fights from every kill-feed row whose team tint was read: rows less than fight_gap_sec apart are one
        fight; more kills for your team = win, more for theirs = loss, a tie = no fight event (Timestream groups it)."""
        out, cur = [], []
        for t, side in sorted(self._team) + [(float("inf"), None)]:
            if cur and t - cur[-1][0] > self.c["fight_gap_sec"]:
                a = sum(1 for _t, s in cur if s == "ally")
                e = sum(1 for _t, s in cur if s == "enemy")
                if a + e >= 2 and a != e:
                    out.append(contract.fight_event(rel(cur[0][0]), rel(cur[-1][0]), "win" if a > e else "loss"))
                cur = []
            if side:
                cur.append((t, side))
        return out
