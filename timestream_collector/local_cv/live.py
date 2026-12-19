"""In-match reading for the 2.0.2 contract: kill feed, ult ring, minimap and the proficiency screen.

Same allowed input as the scoreboard reader: the pixels of the game window as drawn on your screen, read with
Windows' own OCR. Never game files, memory, logs or process internals. OWN PLAYER ONLY:
- kill feed: only rows with YOU become events (a kill you made, or your death), with hero IDs only. The game
  highlights those rows (white); my_name, when set, is a second way to find them. Whose team got a kill comes
  from the killer's name pill colour (purple = your team, red = theirs). Other rows are counted per team for
  fight windows and nothing else; no name ever leaves this module.
- ult: your own ult % box (bottom right) turning yellow -> ult ready / used (older HUDs: a charge ring).
- minimap: your own arrow -> pos {x, y, space: "minimap"}, when the HUD has a minimap (minimap_roi set).
- proficiency screen: your own hero's level and points -> proficiency[].

Everything here is pure (frames and OCR words in, events out) so it can be tested without the game. Regions and
colours come from a calibration profile (calibration\\profiles\\<w>x<h>@<scale>\\calibration.json) that passed
--calibration-check; the defaults below are the ones measured on the user's own HUD.
"""
from __future__ import annotations

import colorsys
import difflib
import hashlib
import math
import re
from dataclasses import dataclass, field
from statistics import median

from .. import contract
from .parse import Word, _lines, _name_match, find_hero, norm

# fractions of the game window: (x0, y0, x1, y1). Measured on the user's own 1680x1050 (16:10) HUD, 2026-12-18:
# kill feed top right (newest row on top, ~0.032 of the height per row), ult % box bottom right, no minimap.
DEFAULTS = {
    "enabled": False,                       # off until --calibration-check passes for this screen
    "killfeed_roi": [0.76, 0.02, 0.995, 0.175],   # stops above the game's FPS / ping overlay
    "ult_box": [0.893, 0.875, 0.976, 0.965],      # the ult % box; null = read a ring (ult_ring) instead
    "ult_ring": [0.5, 0.895, 0.032],              # (centre x, centre y, radius / height): older HUDs only
    "minimap_roi": None,                    # null = no minimap on this HUD (no position reading)
    "arrow_rgb": [255, 214, 64],            # your own arrow's colour on the minimap
    "arrow_tol": 60,
    "ult_ready_rgb": [200, 140, 10],        # the ult box turns this yellow when ready (measured: ~[191, 131, 3])
    "ult_ready_tol": 60,                    # 90 let orange scene light through the see-through box (0.15 at 0 %)
    "ult_box_ready": 0.2,                   # share of the box in ult_ready_rgb = ready (measured 0.35 ready, 0.00 charging)
    "ult_box_used": 0.04,                   # ready, then this low = used
    "ult_ready_fill": 0.92,                 # ring HUDs: share of the ring lit = ready
    "ult_used_fill": 0.2,                   # ring HUDs: ready, then this low = used
    "ult_lit_min": 170,                     # ring HUDs: a ring sample brighter than this counts as lit
    "highlight_min": 0.1,                   # share of white in a kill-feed row = the game's highlight of a row with YOU
    "feed_upscale_below": 900,              # frames shorter than this: the kill-feed crop is enlarged 2x before OCR
    "feed_same_text": 0.6,                  # OCR of the same row differs frame to frame (lossy, small text): this alike = same row
    "fight_gap_sec": 20.0,                  # Timestream's own gap: 20 s without a kill = a new fight
    "feed_memory_sec": 8.0,                 # a kill-feed row seen again within this is the same row (rows stay ~5-6 s)
    "pos_max_age_sec": 3.0,                 # a minimap reading this old or newer is "your position" at an event
    "name_match": 0.75,
    "portrait_size": 16,                    # portraits are sampled on this many points a side for their colour histogram
    "portrait_min_conf": 0.65,              # a portrait match below this stays hero null (same hero measured >= 0.72)
    "portrait_min_margin": 0.15,            # ... and so does one without this lead over the next hero
    "portrait_other_floor": 0.45,           # ... or over this, what an unknown hero scores (measured <= 0.42)
    "require_check": True,                  # no live events until --calibration-check passed for this screen
    "profile": "auto",                      # calibration profile: "auto" = <width>x<height>@<scale %> of the game window
    "calibration_dir": None,                # default: calibration\\ next to collector.py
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


def ult_box_fill(frame, box=DEFAULTS["ult_box"], rgb=DEFAULTS["ult_ready_rgb"], tol: float = DEFAULTS["ult_ready_tol"],
                 nx: int = 24, ny: int = 16) -> float:
    """Share (0..1) of the ult box in the 'ready' colour (the box turns yellow when your ult is ready)."""
    x0, y0, x1, y1 = roi_box(box, frame.width, frame.height)
    hit = 0
    for j in range(ny):
        for i in range(nx):
            if _close(_rgb_at(frame, int(x0 + (i + 0.5) * (x1 - x0) / nx), int(y0 + (j + 0.5) * (y1 - y0) / ny)), rgb, tol):
                hit += 1
    return hit / (nx * ny)


def ult_level(frame, c: dict) -> tuple[float, float, float]:
    """(reading, ready at, used at) for whichever ult display the profile has."""
    if c.get("ult_box"):
        return ult_box_fill(frame, c["ult_box"], c["ult_ready_rgb"], c["ult_ready_tol"]), c["ult_box_ready"], c["ult_box_used"]
    return ult_fill(frame, c["ult_ring"], c["ult_lit_min"]), c["ult_ready_fill"], c["ult_used_fill"]


# ------------------------------------------------------------------ minimap

def arrow_pos(frame, roi=DEFAULTS["minimap_roi"], rgb=DEFAULTS["arrow_rgb"], tol: float = DEFAULTS["arrow_tol"],
              step: int = 2, min_px: int = 4) -> dict | None:
    """Centroid of your arrow's colour inside the minimap crop, normalized to that crop (0..1), or None."""
    if not roi:
        return None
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
    hero_conf: float = 0.0         # the portrait match's confidence (0 when not tried)
    box: tuple | None = None       # the row's box in frame pixels (for calibration crops), when a frame was given
    text: str = ""                 # the row's text, only to tell rows apart while they stay on screen (never sent)
    highlighted: bool = False      # the game's white highlight: a row with you in it
    portraits: dict | None = None  # rows with you: {"other": box, "you": box} in frame pixels (calibration crops)


class PortraitMatcher:
    """Matches a kill-feed portrait to a hero ID by its colours: a hue x brightness histogram of the crop (the white
    row highlight left out), compared by histogram intersection (0..1). Colours survive the few pixels a crop shifts
    between frames and video compression; a pixel-by-pixel comparison did not (same hero: 0.0 on 3 of 5 frames).
    Measured on the user's clip: same hero 0.72-0.94, different heroes 0.22-0.42.

    Templates are YOUR crops of the game's own portraits (calibration profiles' portraits\\<hero name>[.variant].png,
    or state\\portraits\\<heroId>.png); none ship with this tool. A hero may have several variants.
    It never guesses: a match needs confidence >= min_conf AND a lead of min_margin over the best OTHER hero, or over
    other_floor (what an unknown hero typically scores) when fewer heroes have templates; else the hero is None
    (Timestream still counts the kill / death, without a hero)."""

    BINS = 12 * 2 + 4

    def __init__(self, templates: dict | None = None, size: int = 16, max_diff: float | None = None,
                 min_conf: float = 0.65, min_margin: float = 0.15, other_floor: float = 0.45):
        self.templates: dict[str, list[list[float]]] = {}
        for hid, t in (templates or {}).items():
            self.templates[hid] = t if t and isinstance(t[0], list) else [t]
        self.size, self.min_conf, self.min_margin, self.other_floor = size, min_conf, min_margin, other_floor

    def vector(self, frame, box: tuple[int, int, int, int]) -> list[float]:
        x0, y0, x1, y1 = box
        n = self.size
        h = [0.0] * self.BINS
        for j in range(n):
            for i in range(n):
                r, g, b = _rgb_at(frame, int(x0 + (i + 0.5) * (x1 - x0) / n), int(y0 + (j + 0.5) * (y1 - y0) / n))
                if min(r, g, b) > 200:
                    continue                            # the white highlight around a row with you
                hh, sat, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
                if sat < 0.25:
                    h[24 + min(3, int(v * 4))] += 1
                else:
                    h[min(11, int(hh * 12)) * 2 + (v > 0.55)] += 1
        t = sum(h) or 1.0
        return [x / t for x in h]

    def add(self, hero_id: str, frame, box) -> None:
        if contract.is_hero_id(hero_id):
            self.templates.setdefault(hero_id, []).append(self.vector(frame, box))

    def scores(self, frame, box) -> list[tuple[float, str]]:
        """(confidence 0..1, hero ID) for every hero, best first: the best histogram intersection over its variants."""
        v = self.vector(frame, box)
        out = []
        for hid, variants in self.templates.items():
            out.append((max(sum(min(a, b) for a, b in zip(v, t)) for t in variants), hid))
        return sorted(out, reverse=True)

    def match_conf(self, frame, box) -> tuple[str | None, float]:
        sc = self.scores(frame, box) if self.templates else []
        if not sc:
            return None, 0.0
        conf, hid = sc[0]
        runner = max(sc[1][0] if len(sc) > 1 else 0.0, self.other_floor)
        if conf < self.min_conf or conf - runner < self.min_margin:
            return None, round(conf, 2)
        return hid, round(conf, 2)

    def match(self, frame, box) -> str | None:
        return self.match_conf(frame, box)[0]


def _groups(line: list[Word]) -> list[list[Word]]:
    """Split a kill-feed line into name groups at the widest gap (where the weapon / ability icon sits)."""
    if len(line) < 2:
        return [line]
    gaps = [(line[i + 1].x - (line[i].x + line[i].w), i) for i in range(len(line) - 1)]
    g, i = max(gaps)
    if g < (median(w.h for w in line) or 1) * 0.8:
        return [line]
    return [line[: i + 1], line[i + 1:]]


def _grid(frame, box, nx: int, ny: int) -> list[tuple[int, int, int]]:
    x0, y0, x1, y1 = box
    return [_rgb_at(frame, int(x0 + (x1 - x0) * (i + 0.5) / nx), int(y0 + (y1 - y0) * (j + 0.5) / ny))
            for j in range(ny) for i in range(nx)]


def hue_team(px) -> str | None:
    """'ally' (purple / blue: your team's colour in the kill feed) or 'enemy' (red) from a group of pixels, or None.
    A hue rule, not a fitted colour: it holds on both the dark name pills and the white highlighted row."""
    red = purple = 0
    for r, g, b in px:
        if max(r, g, b) - min(r, g, b) < 40:
            continue
        if r > b + 50 and r > g + 40:
            red += 1
        elif b > r + 10 and b > g + 30:
            purple += 1
    n = red + purple
    if n < 4:
        return None
    if red >= 0.65 * n:
        return "enemy"
    if purple >= 0.65 * n:
        return "ally"
    return None


def white_share(frame, box, nx: int = 24, ny: int = 5) -> float:
    px = _grid(frame, box, nx, ny)
    return sum(1 for p in px if min(p) > 200) / len(px)


def row_tint(frame, box) -> list[int]:
    """The median colour of the saturated pixels in a box (reported by --calibrate, for a look)."""
    px = [p for p in _grid(frame, box, 12, 4) if max(p) - min(p) >= 40] or _grid(frame, box, 12, 4)
    return [int(median(p[c] for p in px)) for c in range(3)]


def _white_extent(frame, y0: int, y1: int, x_lo: int, x_hi: int) -> tuple[int, int] | None:
    """Left and right edge of a highlighted (white) row between x_lo and x_hi, from columns that hold white."""
    cols = [x for x in range(x_lo, x_hi) if sum(1 for y in (y0, (y0 + y1) // 2, y1)
                                                  if min(_rgb_at(frame, x, y)) > 200) >= 1]
    return (cols[0], cols[-1]) if len(cols) >= 4 else None


def _white_rows(frame, roi: tuple[int, int, int, int], min_share: float = 0.12) -> list[tuple[int, int]]:
    """y ranges of white (highlighted) rows inside the kill-feed area, found from pixels alone (OCR can miss them)."""
    x0, y0, x1, y1 = roi
    xs = range(x0, x1, max(1, (x1 - x0) // 64))
    min_h = max(3, int(frame.height * 0.008))
    runs, start = [], None
    for y in range(y0, y1, 2):
        lit = sum(1 for x in xs if min(_rgb_at(frame, x, y)) > 200) / len(xs) >= min_share
        if lit and start is None:
            start = y
        elif not lit and start is not None:
            if y - start >= min_h:
                runs.append((start, y))
            start = None
    if start is not None and y1 - start >= min_h:
        runs.append((start, y1))
    return runs


def _red_side(frame, x0: int, x1: int, y0: int, y1: int) -> str | None:
    """In a highlighted row: which half holds the red (enemy) text, 'left' or 'right'."""
    xs = []
    for x in range(x0, x1):
        for y in range(y0, y1 + 1, max(1, (y1 - y0) // 4)):
            r, g, b = _rgb_at(frame, x, y)
            if max(r, g, b) - min(r, g, b) >= 40 and r > b + 50 and r > g + 40:
                xs.append(x)
    if len(xs) < 4:
        return None
    mid = (x0 + x1) / 2
    right = sum(1 for x in xs if x > mid) / len(xs)
    return "right" if right >= 0.7 else "left" if right <= 0.3 else None


def read_feed(words: list, my_name: str, frame=None, offset: tuple[int, int] = (0, 0), portraits: PortraitMatcher | None = None,
              cfg: dict | None = None) -> list[FeedRow]:
    """Kill-feed rows, top first, from OCR words of the kill-feed area (`offset` added to their boxes = frame pixels).

    A row is [killer portrait][killer name][weapon][victim name][victim portrait]. Rows with you are highlighted
    white by the game: the red name in one is the enemy, so red on the right = you killed them, on the left = they
    killed you. With my_name set, a row naming you counts too. Whose team got a kill = the killer pill's hue.
    The other player's portrait (outside the row on their side) is matched to a hero ID; no name is kept."""
    c = {**DEFAULTS, **(cfg or {})}
    ox, oy = offset
    ws = [w if isinstance(w, Word) else Word.of(w) for w in words]
    if ox or oy:
        ws = [Word(w.text, w.x + ox, w.y + oy, w.w, w.h) for w in ws]
    roi = roi_box(c["killfeed_roi"], frame.width, frame.height) if frame is not None else None
    rows = []
    for line in _lines(ws):
        groups = _groups(line)
        text = "|".join(norm("".join(w.text for w in g)) for g in groups)   # killer | victim, kept apart for dedupe
        if len(text.replace("|", "")) < 2:
            continue
        sig = hashlib.sha1(text.encode()).hexdigest()[:16]
        mine = None
        other_at = None                         # "left" / "right": where the other player in your row sits
        if my_name and len(groups) == 2:
            left, right = (_name_match(g, my_name) for g in groups)
            if max(left, right) >= c["name_match"] and abs(left - right) > 0.1:
                mine, other_at = ("kill", "right") if left > right else ("death", "left")
        side = hero = row_box = None
        conf, hl = 0.0, False
        if frame is not None:
            x0 = int(min(w.x for w in line))
            y0 = int(min(w.y for w in line))
            x1 = int(max(w.x + w.w for w in line))
            y1 = int(max(w.y + w.h for w in line))
            h = max(4, int(median(w.h for w in line)))
            ext = None
            if white_share(frame, (x0, y0, x1, y1)) >= c["highlight_min"]:
                lo, hi = (roi[0], roi[2]) if roi else (x0 - 8 * h, x1 + 2 * h)
                ext = _white_extent(frame, y0 + 1, y1 - 1, lo, hi)
            if ext:
                hl = True
                x0, x1 = min(x0, ext[0]), max(x1, ext[1])
                if mine is None:
                    red = _red_side(frame, ext[0], ext[1], y0, y1)
                    if red:
                        mine, other_at = ("kill", "right") if red == "right" else ("death", "left")
            row_box = (int(x0 - h * 2), int(y0 - h * 0.3), int(x1 + h * 2), int(y1 + h * 0.3))
            if mine:
                side = "ally" if mine == "kill" else "enemy"
            elif len(groups) == 2:
                g = groups[0]
                side = hue_team(_grid(frame, (int(min(w.x for w in g)), y0, int(max(w.x + w.w for w in g)), y1), 16, 3))
            pb = None
            if mine:
                you_at = "left" if other_at == "right" else "right"
                pb = {"other": portrait_box((x0, y0, x1, y1), other_at, h, inside=hl),
                      "you": portrait_box((x0, y0, x1, y1), you_at, h, inside=hl)}
                if portraits is not None and portraits.templates:
                    hero, conf = portraits.match_conf(frame, pb["other"])
        rows.append(FeedRow(sig, mine, side, hero, conf, row_box, text, hl, pb if frame is not None else None))
    if roi is not None:   # highlighted rows OCR missed (small stylized names): found by their white alone
        for wy0, wy1 in _white_rows(frame, roi, c["highlight_min"] + 0.02):
            if any(r.box and r.box[1] <= (wy0 + wy1) / 2 <= r.box[3] for r in rows):
                continue
            ext = _white_extent(frame, wy0 + 1, wy1 - 1, roi[0], roi[2])
            red = _red_side(frame, ext[0], ext[1], wy0, wy1) if ext else None
            if not red:
                continue
            mine, other_at = ("kill", "right") if red == "right" else ("death", "left")
            h = max(4, int((wy1 - wy0) * 0.6))
            rb = (ext[0], wy0, ext[1], wy1)
            pb = {"other": portrait_box(rb, other_at, h, inside=True),
                  "you": portrait_box(rb, "left" if other_at == "right" else "right", h, inside=True)}
            hero, conf = (portraits.match_conf(frame, pb["other"])
                          if portraits is not None and portraits.templates else (None, 0.0))
            rows.append(FeedRow("", mine, "ally" if mine == "kill" else "enemy", hero, conf,
                                (ext[0] - 2 * h, wy0, ext[1] + 2 * h, wy1), "", True, pb))
        rows.sort(key=lambda r: r.box[1] if r.box else 0)
    return rows


def portrait_box(row: tuple[int, int, int, int], at: str, h: int, inside: bool = False) -> tuple[int, int, int, int]:
    """The other player's portrait on the given side of a row, square, ~2.2 text heights. In a highlighted row the
    portraits sit INSIDE the white, at its ends (inside=True); otherwise just outside the name text."""
    x0, y0, x1, y1 = row
    cy = (y0 + y1) / 2
    side = h * 2.2
    if inside:
        a = (x1 - h * 0.8 - side) if at == "right" else (x0 + h * 1.1)
    else:
        a = (x1 + h * 0.4) if at == "right" else (x0 - h * 0.4 - side)
    return int(a), int(cy - side / 2), int(a + side), int(cy + side / 2)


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
    _seen: list = field(default_factory=list)          # (row text, last time seen, mine): in memory only
    _mine: list = field(default_factory=list)          # (t, "kill"/"death", other hero, portrait confidence)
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
        if feed_words or frame is not None:   # with no words, a highlighted row with you is still found by pixels
            mem = self.c["feed_memory_sec"]
            for r in read_feed(feed_words or [], self.my_name, frame, feed_offset, self.portraits, self.c):
                if self._known(r, t):
                    continue                                # the same row, still on screen
                if r.mine:
                    self._mine.append((t, r.mine, r.other_hero, r.hero_conf))
                if r.side:
                    self._team.append((t, r.side))
            self._seen = [x for x in self._seen if t - x[1] <= mem]
        if frame is not None:
            level, ready_at, used_at = ult_level(frame, self.c)
            if level >= ready_at:
                self._ult_hi += 1
                if self._ult_hi >= 2 and not self._ult_ready:    # two frames in a row: not a flash
                    self._ult_ready = True
                    self._ult.append((t, "ready"))
            else:
                self._ult_hi = 0
                if self._ult_ready and level <= used_at:
                    self._ult_ready = False
                    self._ult.append((t, "used"))
            if self.c.get("minimap_roi"):
                p = arrow_pos(frame, self.c["minimap_roi"], self.c["arrow_rgb"], self.c["arrow_tol"])
                if p:
                    self._pos.append((t, p))

    def _known(self, r: FeedRow, t: float) -> bool:
        """Seen within feed_memory_sec, allowing for OCR reading the same row a little differently each frame."""
        for i, (text, last, mine) in enumerate(self._seen):
            if t - last <= self.c["feed_memory_sec"] and mine == r.mine and (
                    text == r.text or (r.mine and not (text and r.text))   # a row found by pixels only: same kind = same row
                    or self._same_text(text, r.text)):
                self._seen[i] = (text, t, mine)
                return True
        self._seen.append((r.text, t, r.mine))
        return False

    def _same_text(self, a: str, b: str) -> bool:
        """OCR reads one row a little differently frame to frame; two kills by one player differ in the victim. So the
        killer and victim parts must each be alike (the whole text when a part wasn't split out)."""
        pa, pb = a.split("|"), b.split("|")
        if len(pa) != len(pb):
            pa, pb = [a.replace("|", "")], [b.replace("|", "")]
        return all(difflib.SequenceMatcher(None, x, y).ratio() >= self.c["feed_same_text"] for x, y in zip(pa, pb))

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
        for t, kind, hero, conf in self._mine:
            pos = self._pos_at(t, usable)
            e = contract.kill_event(rel(t), hero, pos) if kind == "kill" else contract.death_event(rel(t), hero, None, pos)
            e["hint"] = {"src": "live_cv", "heroConf": conf}   # an extra field: Timestream ignores it
            out.append(e)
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
