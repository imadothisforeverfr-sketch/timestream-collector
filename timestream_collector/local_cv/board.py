"""Reads the end-of-match scoreboard by its layout: the game draws it in one size per window height, centred, so every
row and column sits at a known place (measured on 1280x720, 1152x720, 1680x1050 and 1920x1080 pictures).

What comes out: all 12 rows as team + hero + numbers, which row is yours (the lilac row with gold numbers), and the
lines at the top right (map, map type, match length). NO NAMES: the name column is never read here, and nothing about
the other rows says who played them.

Also two small reads used during the match: your hero's name on the Tab scoreboard and on hero select, and the match ID
the game prints in the bottom left corner. That line also holds your player ID: it is cut off before anything is kept."""
from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import digits, heroart
from .parse import NAMES, Word, _lines, find_hero, hero_by_id, norm

# layout units (1 = one pixel at 1920x1080), from the centre of the window
ROW_Y = [-271.5 + 48 * i for i in range(6)] + [27.0 + 48 * i for i in range(6)]
COLS = {"kills": (-180, 44), "deaths": (-126, 44), "assists": (-70, 44), "finalHits": (225, 70),
        "damageDealt": (351, 96), "damageBlocked": (484, 96), "healingGiven": (609, 96), "accuracy": (738, 70)}
# 18v18: another table. One list of your 18 players (12 in view, best first), no Medals column, a trophy column first
ROW_Y18 = [-206 + 47 * i for i in range(12)]
COLS18 = {"kills": (39, 44), "deaths": (96, 40), "assists": (149, 44), "finalHits": (291, 70),
          "damageDealt": (417, 96), "damageBlocked": (550, 96), "healingGiven": (676, 96), "accuracy": (804, 70)}
STRIP_CX18 = -592
BOLD = ("kills", "deaths", "assists")
BLANK_X = (-260, 290, 420, 547)      # places in a row with no text: its background colour
TAB_HERO = (-690, 205, -440, 258)    # Tab scoreboard, under your team: your hero's name
MATCH_ID_RE = re.compile(r"(\d{7})(1[789]\d{8})(\d{6,8})(\d{5})(\d{2})$")
MIN_ROWS = 10


@dataclass
class Row:
    team: int                        # 0 = yours, 1 = theirs
    me: bool = False
    hero_id: str | None = None
    hero_conf: float = 0.0
    stats: dict = field(default_factory=dict)
    conf: dict = field(default_factory=dict)
    strip: np.ndarray | None = None   # the hero art, in memory only (ties kill-feed portraits to this row)
    twin: bool = False                # the same hero was shown twice on this team: its picture says nothing
    star: bool = False                # the MVP / SVP mark stands beside it


@dataclass
class Board:
    rows: list[Row] = field(default_factory=list)
    own: int | None = None

    @property
    def me(self) -> Row | None:
        return self.rows[self.own] if self.own is not None else None


def pixels(frame) -> np.ndarray:
    return np.frombuffer(frame.bgra, np.uint8).reshape(frame.height, frame.width, 4)[..., :3]


def scale(frame) -> float:
    return min(frame.width / 1920, frame.height / 1080)


def scales(frame) -> list[float]:
    """The sizes the end scoreboard can have. On a window that isn't 16:9 it first comes up sized by the window's height,
    and after the splash by its width (seen at 1152x720)."""
    a, b = scale(frame), max(frame.width / 1920, frame.height / 1080)
    return [a, b] if b > a * 1.02 else [a]


def cut(px: np.ndarray, s: float, cx: float, cy: float, w: float, h: float) -> np.ndarray:
    """A w x h unit box around (cx, cy) units from the centre of the window."""
    H, W = px.shape[:2]
    x0, y0 = int(round(W / 2 + (cx - w / 2) * s)), int(round(H / 2 + (cy - h / 2) * s))
    x1, y1 = int(round(W / 2 + (cx + w / 2) * s)), int(round(H / 2 + (cy + h / 2) * s))
    return px[max(0, y0):max(1, y1), max(0, x0):max(1, x1)]


def _gold(px: np.ndarray) -> float:
    a = px.reshape(-1, 3).astype(int)
    return float(((a[:, 2] > 150) & (a[:, 1] > 90) & (a[:, 0] < 130) & (a[:, 2] - a[:, 0] > 60)).mean()) if len(a) else 0.0


def own_row(px: np.ndarray, s: float) -> int | None:
    """Your row: gold numbers (nobody else's are), on the lightest purple of your team's six rows."""
    gold, light = [], []
    for y in ROW_Y[:6]:
        gold.append(max(_gold(cut(px, s, cx, y, w * 0.6, 20)) for f, (cx, w) in COLS.items() if f in ("kills", "damageDealt", "damageBlocked")))
        bg = [np.median(cut(px, s, x, y, 16, 24).reshape(-1, 3), 0).sum() for x in BLANK_X]
        light.append(float(np.median(bg)))
    order = sorted(range(6), key=lambda i: -gold[i])
    a, b = order[0], order[1]
    if gold[a] >= 0.05 and gold[a] >= 2 * gold[b]:
        return a
    order = sorted(range(6), key=lambda i: -light[i])
    a, b = order[0], order[1]
    return a if light[a] >= light[b] + 90 else None


def read_row(px: np.ndarray, s: float, i: int, art: heroart.HeroArt | None = None, big: bool = False, mine: bool = False) -> Row:
    """Row i of the 6v6 table, or of the 18v18 one (big)."""
    ys, cols, strip = (ROW_Y18, COLS18, STRIP_CX18) if big else (ROW_Y, COLS, heroart.STRIP_CX)
    r = Row(team=0 if big or i < 6 else 1)
    for f, (cx, w) in cols.items():
        c = cut(px, s, cx, ys[i], w, digits.CELL_H)
        if c.size == 0:
            continue
        v, q = (digits.read_gold if mine else digits.read_rgb)(c, w, "bold" if f in BOLD else "regular", f == "accuracy", 3 if f in BOLD or f == "finalHits" else 6)
        if v is not None and not (f == "accuracy" and v > 100):
            r.stats[f] = v
        r.conf[f] = q if v is not None else 0.0
    a = cut(px, s, strip, ys[i], heroart.STRIP_UW, heroart.STRIP_UH)
    if a.size:
        r.strip = digits.resize(a, heroart.STRIP_W, heroart.STRIP_H)
        if art is not None:
            r.hero_id, r.hero_conf = art.match_strip(r.strip)
    return r


def read_own(frame, art: heroart.HeroArt | None = None) -> tuple[int | None, Row | None]:
    px = pixels(frame)
    best: tuple[int | None, Row | None] = (None, None)
    for s in scales(frame):
        i = own_row(px, s)
        if i is None:
            continue
        r = read_row(px, s, i, art, mine=True)
        r.me = True
        if best[1] is None or len(r.stats) > len(best[1].stats):
            best = (i, r)
        if len(r.stats) == len(COLS):
            break
    return best


def read_own18(frame, art: heroart.HeroArt | None = None) -> tuple[int | None, Row | None]:
    """Your row on the 18v18 scoreboard: the one with gold numbers. None when it isn't among the 12 rows in view."""
    px = pixels(frame)
    for s in scales(frame):
        gold = [max(_gold(cut(px, s, COLS18[f][0], y, COLS18[f][1] * 0.6, 20)) for f in ("kills", "damageDealt", "damageBlocked"))
                for y in ROW_Y18]
        a, b = sorted(range(12), key=lambda i: -gold[i])[:2]
        if gold[a] >= 0.05 and gold[a] >= 2 * gold[b]:
            r = read_row(px, s, a, art, big=True, mine=True)
            if {"kills", "deaths"} <= set(r.stats):
                r.me = True
                return a, r
    return None, None


def read_board(frame, art: heroart.HeroArt | None = None) -> Board | None:
    """All 12 rows, or None when this isn't the 6v6 layout (18v18 has its own: read_own18)."""
    px = pixels(frame)
    for s in scales(frame):
        if sum(1 for i in (0, 6, 11) if len(read_row(px, s, i).stats) >= 2) < 2:
            continue                     # not this size: don't read all twelve
        own = own_row(px, s)
        rows = [read_row(px, s, i, art, mine=i == own) for i in range(12)]
        if sum(1 for r in rows if sum(f in r.stats for f in BOLD) >= 2) < MIN_ROWS:
            continue
        if own is not None:
            rows[own].me = True
        for i in stars(px, s):
            rows[i].star = True
        return Board(rows, own)
    return None


STAR_CX, STAR_W, STAR_H = -865, 84, 36      # where MVP / SVP stands, left of its row


def stars(px: np.ndarray, s: float) -> list[int]:
    """The row with the MVP / SVP mark on each team. Its letters are white: 23-42 % of the box on four real scoreboards, at most
    1 % beside any other row. None for a team where no row stands out."""
    white = [float((cut(px, s, STAR_CX, y, STAR_W, STAR_H)[..., :3].min(-1) > 175).mean()) for y in ROW_Y]
    out = []
    for team in (range(6), range(6, 12)):
        a, b = sorted(team, key=lambda i: -white[i])[:2]
        if white[a] >= 0.12 and white[a] >= 4 * white[b]:
            out.append(a)
    return out


def award(row: Row, result: str | None) -> str | None:
    """The best player of the winners is the MVP, of the losers the SVP."""
    if not row.star or result not in ("win", "loss"):
        return None
    return "MVP" if (row.team == 0) == (result == "win") else "SVP"


def match_score(mid: str | None, end: float, duration: float | None, map_type: str | None, result: str | None, rounds: list | None,
                seen_from: float | None = None) -> str | None:
    """Yours first, "2-1". Domination is best of three, so the number of rounds says it: from the match ID in Quick Play, else from the
    rounds that were seen (two only count when the start was watched too). Other modes: None, Quick Play shows no score there."""
    if result not in ("win", "loss"):
        return None
    n = breaks_from_id(mid, end, duration)
    if n is None:
        k = len(rounds or [])
        n = k - 1 if map_type == "Domination" and (k == 3 or k == 2 and seen_from is not None and seen_from <= 30) else 0
    if n not in (1, 2):
        return None
    return f"2-{n - 1}" if result == "win" else f"{n - 1}-2"


def merge(boards: list[Board]) -> Board | None:
    """One board from several frames: each number is the one most frames agree on (the scene moves behind the see-through
    rows, so a digit unreadable in one frame reads in the next); a tie between two readings is left out."""
    if not boards:
        return None
    out = Board([Row(team=0 if i < 6 else 1) for i in range(12)])
    owns = [b.own for b in boards if b.own is not None]
    out.own = max(set(owns), key=owns.count) if owns else None
    for i, r in enumerate(out.rows):
        r.me = i == out.own
        for f in COLS:
            votes: dict[int, float] = {}
            for b in boards:
                if f in b.rows[i].stats:
                    votes[b.rows[i].stats[f]] = votes.get(b.rows[i].stats[f], 0.0) + b.rows[i].conf.get(f, 0.0)
            top = sorted(votes.items(), key=lambda x: -x[1])
            if top and (len(top) == 1 or top[0][1] >= top[1][1] * 1.3):
                r.stats[f] = top[0][0]
                same = [b.rows[i].conf.get(f, 0.0) for b in boards if b.rows[i].stats.get(f) == top[0][0]]
                r.conf[f] = round(max(same) * len(same) / sum(f in b.rows[i].stats for b in boards), 2)     # frames that say otherwise make it less sure
        r.star = 2 * sum(b.rows[i].star for b in boards) > len(boards)
        heroes = [(b.rows[i].hero_conf, b.rows[i].hero_id) for b in boards if b.rows[i].hero_id]
        if heroes:
            ids = [h for _c, h in heroes]
            r.hero_id = max(set(ids), key=ids.count)
            r.hero_conf = max(c for c, h in heroes if h == r.hero_id)
        strips = [b.rows[i].strip for b in boards if b.rows[i].strip is not None]
        r.strip = np.median(np.stack(strips), 0) if strips else None
    return no_twins(out)


def no_twins(b: Board) -> Board:
    """A team can't have the same hero twice, but the game has shown it (2026-12-23, its own display bug): then neither row
    says who it was, so both stay unknown instead of naming a wrong hero."""
    n = Counter((r.team, r.hero_id) for r in b.rows if r.hero_id)
    for r in b.rows:
        if r.hero_id and n[r.team, r.hero_id] > 1:
            r.hero_id, r.hero_conf, r.twin = None, 0.0, True
    return b


# ------------------------------------------------------------------ small text boxes

def _ocr(ocr, a: np.ndarray, up: int) -> list[Word]:
    a = digits.resize(np.pad(a, ((6, 6), (6, 6), (0, 0)), mode="edge"), (a.shape[1] + 12) * up, (a.shape[0] + 12) * up)
    b = np.dstack([a, np.full(a.shape[:2], 255.0)]).clip(0, 255).astype(np.uint8)
    out = ocr.read(np.ascontiguousarray(b).tobytes(), b.shape[1], b.shape[0])
    return [w if isinstance(w, Word) else Word.of(w) for w in out]


def _up(s: float) -> int:
    return 2 if s >= 0.85 else 3


def title(s: str) -> str:
    return " ".join(w[:1].upper() + w[1:].lower() for w in s.split())


def map_name(text: str) -> str | None:
    """'YGGSGARD-ROYAL PALACE' -> 'Royal Palace', in Timestream's spelling; a map this list doesn't have yet comes
    through as the game writes it."""
    n = norm(text)
    if len(n) < 4:
        return None
    hit = [m for m in NAMES["maps"] if norm(m) in n]
    if hit:
        return max(hit, key=len)
    tail = norm(text.split("-", 1)[1]) if "-" in text else n
    best = max(NAMES["maps"], key=lambda m: difflib.SequenceMatcher(None, norm(m), tail).ratio())
    if difflib.SequenceMatcher(None, norm(best), tail).ratio() >= 0.8:
        return best
    t = text.rsplit("-", 1)[1].strip() if "-" in text else ""     # "K'UN-LUN-SHENLOONG ARENA": the last part is the map
    return title(t)[:40] if re.fullmatch(r"[A-Z' -]{4,40}", t) else None


def parse_info(words: list[Word]) -> dict:
    """The lines at the top right of the end scoreboard, above the match length: map, then map type."""
    out: dict = {}
    for ln in _lines(words):
        u = " ".join(w.text for w in ln).upper()
        kind = next((k for k in ("DOMINATION", "CONVERGENCE", "CONVOY")
                     if len(ln) == 1 and difflib.SequenceMatcher(None, k, norm(u)).ratio() > 0.75), None)
        if kind:
            out["mapType"] = title(kind)
        elif "map" not in out and map_name(u):
            out["map"] = map_name(u)
    return out


CLOCK_BOX = (106, 60, 26, 82)        # units from the right and top edges: left, top, right, bottom


def read_info(frame, ocr) -> dict:
    """{map, mapType, durationSec} as far as they can be read (they fade in a moment after the scoreboard)."""
    px, s = pixels(frame), scale(frame)
    W = frame.width
    x1, y0, x0, y1 = CLOCK_BOX
    sec, _conf = digits.read_clock(px[int(round(y0 * s)):int(round(y1 * s)), int(round(W - x1 * s)):int(round(W - x0 * s))], x1 - x0, y1 - y0)
    a = px[int(12 * s):int(62 * s), int(W - 620 * s):int(W - 10 * s)]
    out: dict = {}
    for up in (_up(s), 1, 3):
        for k, v in parse_info(_ocr(ocr, a, up)).items():
            out.setdefault(k, v)
        if "map" in out:
            break
    if sec:
        out["durationSec"] = sec
    return out


def parse_match_id(text: str, now: float | None = None) -> str | None:
    """'UID: ... | 1234567_1797000000_1234567_11001_12' -> the match ID alone. The player ID before it is dropped here.
    The second part is the time the game made the match: it must be within a day of now, so a misread digit fails."""
    d = re.sub(r"\D", "", text.rsplit("|", 1)[-1]) if "|" in text else re.sub(r"\D", "", text)
    m = MATCH_ID_RE.search(d[-32:])
    if not m:
        return None
    if now is not None and not -86400 < now - int(m.group(2)) < 86400:
        return None
    return "_".join(m.groups())


def from_match_id(mid: str | None) -> tuple[str | None, str | None]:
    """(map, mode) the match ID stands for: its third part starts with the number of the map, and a map has one number in
    Quick Play and another in Competitive. (None, None) for a number not in the list (a new map, another mode)."""
    p = (mid or "").split("_")
    if len(p) == 5 and p[3] == "11001":
        for mode, ids in NAMES["mapIds"].items():
            if p[2][:4] in ids and len(p[2]) == 7:
                return ids[p[2][:4]], mode
    return None, None


def length_from_id(mid: str | None, end: float, rounds: int = 0) -> int | None:
    """Roughly how long the match that ended at `end` was, when the game never showed it: the match ID says when it was made,
    and loading and hero pick take the same time every match (116 past games: 86-99 s in Quick Play; on Domination maps about 162,
    or 221 with a third round; in Competitive about 298, more when both teams attack twice)."""
    where, mode = from_match_id(mid)
    if mode is None:
        return None
    dom = where in NAMES["domination"]
    before = 298 if mode == "Competitive" else (221 if rounds >= 2 else 162) if dom else 95
    n = round(end - int(mid.split("_")[1]) - before)
    return n if 60 <= n <= 2400 else None


ROUND_BREAK = 59                 # seconds between two rounds, which the match length leaves out


def breaks_from_id(mid: str | None, end: float, duration: float | None) -> int | None:
    """How many breaks between rounds a match had, or None when the match ID can't say. Quick Play only: loading and hero pick
    take 86-99 s there (about 104 on Domination maps), and what is left over is breaks of 59 s. Other modes there have none."""
    where, mode = from_match_id(mid)
    if mode != "Quick Play" or not duration:
        return None
    if where not in NAMES["domination"]:
        return 0
    return min(2, max(1, round((end - int(mid.split("_")[1]) - duration - 104) / ROUND_BREAK)))


def read_match_id(frame, ocr, now: float | None = None) -> str | None:
    px, s = pixels(frame), scale(frame)
    a = px[int(frame.height - 24 * s):frame.height - 1, 0:int(560 * s)]
    text = lambda px_, up: "".join(w.text for w in sorted(_ocr(ocr, px_, up), key=lambda w: w.x))   # noqa: E731
    return parse_match_id(text(a, 3 if s >= 0.85 else 4), now) or \
        parse_match_id(text(no_underscores(px[int(frame.height - 24 * s):, 0:int(400 * s)], s), max(1, round(2.7 / s))), now)


def no_underscores(a: np.ndarray, s: float) -> np.ndarray:
    """The ID line with its underscores painted over and room above and below: with them, Windows' OCR drops the whole
    ID on some window sizes (seen at 2560x1440). An underscore is a column that is bright only at the very bottom."""
    b = a[..., :3].astype(np.uint8).copy()
    g, bg = b.min(-1).astype(float), np.median(b.reshape(-1, 3), 0).astype(np.uint8)
    on, foot = g > np.median(g) + 30, int(b.shape[0] - 7 * s)
    b[:, on[foot + int(2 * s):].any(0) & ~on[int(6 * s):foot + int(s)].any(0)] = bg
    room = np.full((int(10 * s), b.shape[1], 3), bg, np.uint8)
    return np.vstack([room, b, room])


CARD_BOX = (0.34, 0.55, 0.66, 0.605)     # shares of the window: the line under the map's name on the loading screen


def card_mode(text: str) -> str | None:
    """'QUICK MATCH - DOMINATION' -> 'Quick Play'. '' = another mode; None = not that line."""
    u = norm(text)
    # the dash and the slanted letters come out as "NDMINATION" at 2560x1440: the end of the line has to be close, not exact
    if not any(k in u or difflib.SequenceMatcher(None, u[-len(k):], k).ratio() >= 0.8 for k in ("DOMINATION", "CONVERGENCE", "CONVOY")):
        return None
    u = u.replace("OUICK", "QUICK")
    return "Quick Play" if "QUICKMATCH" in u or "QUICKPLAY" in u else "Competitive" if "COMPETITIVE" in u or "RANKED" in u else ""


def read_card_mode(frame, ocr) -> str | None:
    """The loading screen before a match names the mode; nothing later does."""
    px = pixels(frame)
    H, W = px.shape[:2]
    x0, y0, x1, y1 = CARD_BOX
    a = px[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]
    best = None
    for up in dict.fromkeys((_up(scale(frame)), 1)):      # one size of letters reads where the other doesn't
        text = "".join(w.text for w in _ocr(ocr, a, up))
        m = card_mode(text)
        if m:
            return m
        best = m if best is None else best
        if len(norm(text)) < 6:           # nothing written there: don't read it twice
            break
    return best


def read_tab_hero(frame, ocr) -> str | None:
    """Hold Tab: your hero's name is written under your team. Hero ID, or None when that board isn't up."""
    px, s = pixels(frame), scale(frame)
    x0, y0, x1, y1 = TAB_HERO
    a = cut(px, s, (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0)
    if a.mean() > 110:                    # that strip is dark navy: skip the OCR when it plainly isn't there
        return None
    return hero_from(" ".join(w.text for w in _ocr(ocr, a, _up(s))))


# the Tab scoreboard (measured at 2560x1440, 2026-12-23): K / D / A of all twelve, and your own line under your team
TAB_Y = [-208.5 + 72 * i for i in range(6)]
TAB_COLS = ({"kills": -174, "deaths": -112, "assists": -50}, {"kills": 614, "deaths": 676, "assists": 738})
TAB_ME_Y = 219
TAB_ZOOM, TAB_ME_ZOOM = 0.85, 0.76      # its digits are larger than the end scoreboard's by this much
TAB_ME = {"accuracy": (-340, 76), "damageDealt": (-225, 100), "damageBlocked": (-87, 100), "healingGiven": (47, 100)}


def tab_line(words: list[Word], s: float, up: int) -> dict:
    """Your own numbers from the words of that strip (its left edge is at -430 units)."""
    out: dict = {}
    for w in words:
        x = (w.x + w.w / 2) / up / s - 430 - 6 / s
        f = min(TAB_ME, key=lambda k: abs(TAB_ME[k][0] - x))
        t = w.text.replace(" ", "").replace(".", ",")
        if abs(TAB_ME[f][0] - x) > 50:
            continue
        m = re.fullmatch(r"(\d{1,3}?)(?:%|0/0|o/o|0/o|o/0)", t) if f == "accuracy" else re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", t)
        if m:
            v = int(m.group(1) if f == "accuracy" else t.replace(",", ""))
            if f != "accuracy" or v <= 100:
                out[f] = v
    return out


def read_tab(frame, ocr=None) -> Board | None:
    """The scoreboard while Tab is held: all twelve K / D / A so far, and your damage, blocked, healing and accuracy.
    None when it isn't up. The order of the rows isn't the end scoreboard's."""
    px, s = pixels(frame), scale(frame)
    rows = []
    for i in range(12):
        r = Row(team=0 if i < 6 else 1)
        for f, cx in TAB_COLS[r.team].items():
            v, q = digits.read_rgb(cut(px, s, cx, TAB_Y[i % 6], 44 / TAB_ZOOM, digits.CELL_H / TAB_ZOOM), 44, "bold", False, 3)
            if v is not None:
                r.stats[f], r.conf[f] = v, q
        rows.append(r)
    if sum(len(r.stats) == 3 for r in rows) < 8:
        return None
    gold = [max(_gold(cut(px, s, cx, y, 26, 20)) for cx in TAB_COLS[0].values()) for y in TAB_Y]
    a, b = sorted(range(6), key=lambda i: -gold[i])[:2]
    own = a if gold[a] >= 0.05 and gold[a] >= 2 * gold[b] else None
    if own is not None:
        rows[own].me = True
        if ocr is not None:                   # this line's narrow 0 looks like an 8 to the digit shapes: the OCR reads it right
            up = _up(s)
            for f, v in tab_line(_ocr(ocr, cut(px, s, -150, TAB_ME_Y - 3, 560, 34), up), s, up).items():
                rows[own].stats[f], rows[own].conf[f] = v, 0.9
        for f, (cx, w) in TAB_ME.items():
            if ocr is None or f in rows[own].stats or f == "accuracy":
                continue
            v, q = digits.read_rgb(cut(px, s, cx, TAB_ME_Y, w / TAB_ME_ZOOM, digits.CELL_H / TAB_ME_ZOOM), w, "bold", f == "accuracy", 3 if f == "accuracy" else 6)
            if v in (0, 8):                   # a single digit is all the OCR leaves out
                rows[own].stats[f], rows[own].conf[f] = 0, q
    return Board(rows, own)


BAN_BOX = (440, 90, 440, 110)        # units around the middle of the word BANS: left, up, right, down
BAN_SIZES = (24, 28, 32, 36, 40, 46, 52, 60)     # how high the pictures might be, in units: not measured on a real screen yet


def bans_area(frame, words: list) -> np.ndarray | None:
    """The part of the end scoreboard around the word BAN / BANS (ranked only), or None. Read after the match, never in
    the ban and pick phase."""
    for w in words:
        w = w if isinstance(w, Word) else Word.of(w)
        if norm(w.text) in ("BAN", "BANS"):
            s, px = scale(frame), pixels(frame)
            l, u, r, d = (int(v * s) for v in BAN_BOX)
            return px[max(0, int(w.cy) - u):int(w.cy) + d, max(0, int(w.cx) - l):int(w.cx) + r]
    return None


def read_bans(area: np.ndarray, s: float, art: heroart.HeroArt | None, seen: list | None = None) -> tuple[int, list[str]]:
    """(picture height in units, hero IDs) of the banned heroes in a bans_area(); s = that frame's scale. The size is
    the one that names the most of them; (0, []) when nothing is clear. seen gets the best looks at every size (hero IDs and numbers)."""
    best: tuple[int, list] = (0, [])
    if art and min(area.shape[:2]) >= 10:
        for size in BAN_SIZES:
            k = heroart.FEED_H / (size * s)
            tops: list = []
            got = heroart.find_all(art, digits.resize(area, max(1, int(round(area.shape[1] * k))), max(1, int(round(area.shape[0] * k)))), tops=tops)
            if seen is not None:
                seen.append({"size": size, "named": len(got), "best": tops})
            if (len(got), sum(g[1] for g in got)) > (len(best[1]), sum(g[1] for g in best[1])):
                best = (size, got)
    return best[0], [g[0] for g in best[1]]


def hero_from(text: str) -> str | None:
    n = norm(text)
    if len(n) < 4:
        return None
    h = find_hero(text)
    if h:
        return h["id"]
    best = max(NAMES["heroes"], key=lambda h: difflib.SequenceMatcher(None, norm(h["name"]), n).ratio())
    return best["id"] if difflib.SequenceMatcher(None, norm(best["name"]), n).ratio() >= 0.8 else None


def lobby(b: Board, mine: list[str] | None = None, result: str | None = None) -> list[dict]:
    """mine: your heroes, most played first. Contract lobby rows: team, whose row is yours, hero ID and numbers. No names, no IDs of players."""
    out = []
    for r in b.rows:
        row = {"team": r.team, "isMe": r.me, "heroIds": list(mine) if r.me and mine else [r.hero_id] if r.hero_id else []}
        for f in ("kills", "deaths", "assists", "damageDealt", "healingGiven", "damageBlocked"):
            row[f] = r.stats.get(f)
        if award(r, result):
            row["award"] = award(r, result)
        out.append(row)
    return out


def role_of(hid: str | None) -> str | None:
    return (hero_by_id(hid) or {}).get("role")


HUD_BOX = (50, 215, 200, 55)         # units: left, right from the left edge; top, bottom from the bottom edge
HUD_ME, HUD_OTHER = (1.25, 19, 10), (1.35, 20, 10)      # how much bigger than the kill feed's picture, and where in the box
MIN_HUD = 0.5                        # measured: the right hero 0.55-0.82, anything else <= 0.41


def read_hud(px: np.ndarray, art: heroart.HeroArt | None) -> tuple[int, str | None, float]:
    """The hero picture at the bottom left. (1, hero, score): you're playing that hero. (-1, None, score): you're dead: the
    picture has moved up and in, and shows the player you're watching. (0, None, score): neither (Tab, hero pick, a
    menu, a look this tool has no picture of)."""
    if art is None or not art.heroes:
        return 0, None, 0.0
    H, W = px.shape[:2]
    s = min(W / 1920, H / 1080)
    x0, x1, y0, y1 = HUD_BOX
    a = px[int(H - y0 * s):int(H - y1 * s), int(x0 * s):int(x1 * s)]
    best = 0.0
    for kind, (r, y, x) in ((1, HUD_ME), (-1, HUD_OTHER)):
        hid, c = art.match_feed(digits.resize(a, int((x1 - x0) / 2 / r), int((y0 - y1) / 2 / r)), x, y, 2, 2)
        best = max(best, c)
        if hid and c >= MIN_HUD:
            return kind, hid if kind == 1 else None, c
    return 0, None, best


RESPAWN_BOX = (20, 20, 150, 120)     # units from the top left corner: the big yellow seconds until you're back ("12s")
RESPAWN_K, RESPAWN_AT = 0.6, (22, 38, 32, 41)    # brings them to the clock digits' size; where the first digit's middle is then
MIN_RESPAWN = 0.57                   # measured on recordings: 0.62-0.74 with the countdown up, at most 0.49 without


VIEW_BOX = (150, 60, 350, 130)       # next to it: "PAST LIVES" or "SPECTATING"
MIN_VIEW = 0.5                       # measured on 32 recordings: 0.64 and up with the word there, at most 0.35 without
_views: dict | None = None


def view(px: np.ndarray) -> str | None:
    """Whose game is on screen while you're dead: "replay" (PAST LIVES: your last seconds as the one who killed you saw them,
    so the two teams' colours are swapped), "watching" (SPECTATING: a teammate's, whose own kills are the white rows), else None."""
    global _views
    s = min(px.shape[1] / 1920, px.shape[0] / 1080)
    x0, y0, x1, y1 = (int(v * s) for v in VIEW_BOX)
    q = digits.resize(px[y0:y1, x0:x1, :3], VIEW_BOX[2] - VIEW_BOX[0], VIEW_BOX[3] - VIEW_BOX[1])
    b, g, r = q[..., 0], q[..., 1], q[..., 2]
    m = ((np.minimum(r, g) - b > 60) & (np.abs(r - g) < 80) & (r > 150)).astype(np.float64)
    if m.mean() < 0.05:
        return None
    if _views is None:
        with np.load(Path(__file__).parents[1] / "data" / "views.npz") as z:
            _views = {k: z[k].astype(np.float64) for k in z.files}
    p, size = np.pad(m, ((4, 4), (40, 40))), (96, 320)
    F, one, two = np.fft.rfft2(p, size), *(np.pad(x, ((1, 0), (1, 0))).cumsum(0).cumsum(1) for x in (p, p * p))
    got = []
    for name, t in _views.items():
        t = t - t.mean()
        h, w = t.shape
        box = lambda c: c[h:, w:] - c[:-h, w:] - c[h:, :-w] + c[:-h, :-w]   # noqa: B023, E731
        num = np.fft.irfft2(F * np.conj(np.fft.rfft2(t, size)), size)[:p.shape[0] - h + 1, :p.shape[1] - w + 1]
        sd = np.sqrt(np.clip(box(two) - box(one) ** 2 / (h * w), 0, None))
        got.append((float((num / ((sd + 4) * np.linalg.norm(t))).max()), name))
    top, name = max(got)
    return name if top >= MIN_VIEW else None


def respawning(px: np.ndarray) -> bool:
    """The countdown the game shows top left from the moment you die until you're back, over your own last view, the replay
    of it and the players you watch alike. Its colour first; then a digit's shape in its one place (the big VICTORY is gold too)."""
    s = min(px.shape[1] / 1920, px.shape[0] / 1080)
    x0, y0, x1, y1 = (int(v * s) for v in RESPAWN_BOX)
    q = px[y0:y1, x0:x1, :3].astype(int)
    b, g, r = q[..., 0], q[..., 1], q[..., 2]
    m = np.clip((np.minimum(r, g) - b - 25) / 60.0, 0, 1) * (np.abs(r - g) < 80)
    if (m > 0.5).mean() < 0.04:
        return False
    c = digits.resize(np.dstack([m] * 3), max(1, int(m.shape[1] * RESPAWN_K / s)), max(1, int(m.shape[0] * RESPAWN_K / s)))[..., 0]
    p, (xa, xb, ya, yb) = np.pad(c, digits.CH), RESPAWN_AT
    w = np.stack([p[y + digits.CH - digits.CH // 2:y + digits.CH + digits.CH // 2, x + digits.CH - digits.CW // 2:x + digits.CH + digits.CW // 2]
                  for y in range(ya, yb + 1, 2) for x in range(xa, xb + 1)])
    return float((digits._unit(w).reshape(len(w), -1) @ digits._unit(digits.shapes()["clock"]).reshape(10, -1).T).max()) >= MIN_RESPAWN


def hud_look(px: np.ndarray) -> np.ndarray:
    """Your own hero's picture from the HUD, the size of a labelled kill feed picture (heroes only, no names there)."""
    H, W = px.shape[:2]
    s = min(W / 1920, H / 1080)
    x0, x1, y0, y1 = HUD_BOX
    r, y, x = HUD_ME
    a = digits.resize(px[int(H - y0 * s):int(H - y1 * s), int(x0 * s):int(x1 * s)], int((x1 - x0) / 2 / r), int((y0 - y1) / 2 / r))
    px_, py = heroart.FEED_PAD
    return a[y - py:y + heroart.FEED_H + py, x - px_:x + heroart.FEED_W + px_]


def read_pick(frame, ocr) -> str | None:
    """The hero pick screen writes the name of the hero you're on in big letters at the left, in one line or two."""
    px, s = pixels(frame), scale(frame)
    H = frame.height
    a = px[int(H - 425 * s):int(H - 290 * s), int(30 * s):int(430 * s)]
    for up in (1, 2):                    # a short name (HELA) is missed at one size and read at the other
        ws = [w for w in _ocr(ocr, a, up) if w.h >= 18 * s * up]
        hid = hero_from("".join(w.text for ln in _lines(ws) for w in ln)) if ws else None
        if hid:
            return hid
    return None


def read_ult(frame) -> int | None:
    """Your ult charge in percent from the number bottom right, or None when no number is there."""
    px, s = pixels(frame), scale(frame)
    x1, y1, x0, y0 = digits.ULT_BOX
    a = px[int(frame.height - y1 * s):int(frame.height - y0 * s), int(frame.width - x1 * s):int(frame.width - x0 * s)]
    return digits.read_percent(a, x1 - x0, y1 - y0)[0]


def to_frame(a: np.ndarray):
    """A BGR picture as a Frame, for the PNG writer."""
    from .capture import Frame
    b = np.dstack([a[..., :3], np.full(a.shape[:2], 255.0)]).clip(0, 255).astype(np.uint8)
    return Frame(np.ascontiguousarray(b).tobytes(), b.shape[1], b.shape[0])
