"""Turn OCR words from ONE picture of the end-of-match scoreboard into your own stat line.

Pure functions, no screen and no OCR here, so it can be tested with word-list fixtures.
Layout facts it relies on (the same ones Timestream's READ MY SCREEN uses):
- the scoreboard is on screen when both "MEDALS" and "FINAL HITS" are;
- each player row has K/D/A (as "a/b/c" or three numbers) then damage, healing and blocked columns,
  named in a header row above the first player row;
- the big VICTORY / DEFEAT word is stylised, so the result also comes from the strip down the
  left edge: gold after a win, blue after a loss.
Only YOUR row is kept. Other players' names and numbers are read only to find the columns.
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any

NAMES = json.loads((Path(__file__).with_name("game_names.json")).read_text(encoding="utf-8"))
MARKERS = ("MEDALS", "FINAL HITS")
HILITE_MIN, HILITE_LEAD = 0.3, 0.15   # measured: your row 0.81 (lilac), every other row <= 0.10

# header word -> stat field (checked in this order; DAMAGE alone is damage dealt)
HEADERS = (
    ("FINAL HITS", "finalHits"),
    ("DAMAGE TAKEN", "damageTaken"),
    ("DAMAGE BLOCKED", "damageBlocked"),
    ("BLOCKED", "damageBlocked"),
    ("MITIGATED", "damageBlocked"),
    ("HEALING", "healingGiven"),
    ("HEAL", "healingGiven"),
    ("DAMAGE", "damageDealt"),
    ("ACCURACY", "accuracy"),
)
FALLBACK_ORDER = ("damageDealt", "damageBlocked", "healingGiven")  # when the header can't be read (accuracy, "45%", comes after)
DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "I": "1", "l": "1", "|": "1", "S": "5", "s": "5", "B": "8", "Z": "2"})
KDA_RE = re.compile(r"^(\w{1,3})\s*/\s*(\w{1,3})\s*/\s*(\w{1,3})$")


@dataclass
class Word:
    text: str
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @classmethod
    def of(cls, d: dict) -> "Word":
        return cls(str(d["t"]), float(d["x"]), float(d["y"]), float(d["w"]), float(d["h"]))


@dataclass
class Reading:
    is_scoreboard: bool = False
    banner: bool = False                   # VICTORY / DEFEAT or one scoreboard word seen (end of match coming)
    result: str | None = None              # win / loss / draw
    mode_text: str | None = None           # the game's own words, e.g. "QUICK MATCH", "18V18"
    map: str | None = None
    duration_sec: int | None = None
    replay_id: str | None = None
    hero_name: str | None = None
    hero_id: str | None = None
    role: str | None = None
    stats: dict[str, int | float | None] = field(default_factory=dict)
    confidence: dict[str, float] = field(default_factory=dict)
    note: str = ""
    match_id: str | None = None
    map_type: str | None = None
    hold: bool = False                     # more is still to be read off this scoreboard: don't settle on it yet
    votes: int = 0                         # frames of this scoreboard the reading already sums up
    skip: bool = False                     # nothing readable in this one frame of a scoreboard that is up

    def missing(self) -> list[str]:
        need = []
        if not self.is_scoreboard:
            need.append("scoreboard")
        if not self.result:
            need.append("result")
        if not self.hero_id:
            need.append("hero")
        if not self.stats:
            need.append("your row")
        return need


def norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def is_18v18(text: str) -> bool:
    """"BOUNTY ANNIHILATION (18 VS. 18)" and the like; OCR reads an 8 as a B now and then."""
    u = text.upper()
    return re.search(r"(?<!\d)1[8B]\s*(?:V|VS|X)\.?\s*1[8B](?!\d)", u) is not None


def clean_num(text: str) -> tuple[int | None, bool]:
    """'12,345' -> 12345, '12.3K' -> 12300, 'l2' -> 12 (repaired). Returns (value, repaired)."""
    t = text.strip().replace(",", "").replace(" ", "")
    mult = 1
    if t[-1:] in ("K", "k") and len(t) > 1:
        t, mult = t[:-1], 1000
    fixed = t.translate(DIGIT_FIX)
    repaired = fixed != t or mult != 1
    try:
        v = float(fixed) if "." in fixed else int(fixed)
    except ValueError:
        return None, False
    if v < 0:
        return None, False
    return int(round(v * mult)), repaired


def _lines(words: list[Word]) -> list[list[Word]]:
    if not words:
        return []
    med_h = median(w.h for w in words) or 1
    out: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.cy, w.x)):
        if out and abs(w.cy - sum(x.cy for x in out[-1]) / len(out[-1])) < med_h * 0.6:
            out[-1].append(w)
        else:
            out.append([w])
    return [sorted(ln, key=lambda w: w.x) for ln in out]


def _tokens(line: list[Word]) -> list[tuple[str, Word, Any]]:
    """('kda', word, (k, d, a, repaired)) or ('num', word, (value, repaired)) for each number in a line."""
    toks = []
    for w in line:
        m = KDA_RE.match(w.text.strip())
        if m:
            parts = [clean_num(p) for p in m.groups()]
            if all(p[0] is not None for p in parts):
                toks.append(("kda", w, (parts[0][0], parts[1][0], parts[2][0], any(p[1] for p in parts))))
                continue
        v, rep = clean_num(w.text)
        if v is not None and (re.search(r"\d", w.text) or w.text.strip() in ("O", "o")):   # a lone O is OCR's 0
            toks.append(("num", w, (v, rep)))
    return toks


def _count(toks) -> int:
    return sum(3 if t[0] == "kda" else 1 for t in toks)


def find_hero(text: str) -> dict | None:
    n = norm(text)
    if len(n) < 3:
        return None
    best = None
    for h in NAMES["heroes"]:
        hn = norm(h["name"])
        if hn and (hn == n or (len(hn) >= 4 and hn in n)):
            if not best or len(hn) > len(norm(best["name"])):
                best = h
    return best


def hero_by_id(hid: str | None) -> dict | None:
    return next((h for h in NAMES["heroes"] if h["id"] == hid), None)


def _name_match(line: list[Word], my_name: str) -> float:
    target = norm(my_name)
    if not target:
        return 0.0
    words = [w for w in line if not re.fullmatch(r"[\d,./Kk]+", w.text)]
    best = 0.0
    for i in range(len(words)):            # the name may be split over 1-3 OCR words
        for j in range(i + 1, min(i + 4, len(words) + 1)):
            got = norm("".join(w.text for w in words[i:j]))
            if got:
                best = max(best, difflib.SequenceMatcher(None, got, target).ratio())
    return best


def result_from_strip(rgb: tuple[int, int, int] | None) -> str | None:
    """Average colour of the left-edge strip -> win (gold) / loss (blue)."""
    if not rgb:
        return None
    r, _g, b = rgb
    if r > b + 40:
        return "win"
    if b > r + 25:
        return "loss"
    return None


def parse(words: list[Word | dict], width: int, height: int, my_name: str = "",
          strip_rgb: tuple[int, int, int] | None = None, default_hero: str | None = None,
          row_hilite=None) -> Reading:
    """`row_hilite(line) -> 0..1`: how strongly a player row shows the game's own-row highlight (gold numbers);
    used to find your row when my_name is not set or not read (stylized names OCR badly)."""
    ws = [w if isinstance(w, Word) else Word.of(w) for w in words]
    rd = Reading()
    upper = " ".join(w.text.upper() for w in ws)
    flat = norm(upper)
    rd.is_scoreboard = all(norm(m) in flat for m in MARKERS)
    rd.banner = rd.is_scoreboard or any(norm(m) in flat for m in (*MARKERS, "VICTORY", "DEFEAT"))
    if not rd.is_scoreboard:
        rd.note = "not the end-of-match scoreboard (MEDALS and FINAL HITS not both on screen)"
        return rd

    # result: the words when OCR manages them, else the edge strip
    if "VICTORY" in flat:
        rd.result, rd.confidence["result"] = "win", 0.95
    elif "DEFEAT" in flat:
        rd.result, rd.confidence["result"] = "loss", 0.95
    elif re.search(r"\bDRAW\b", upper):
        rd.result, rd.confidence["result"] = "draw", 0.9
    else:
        rd.result = result_from_strip(strip_rgb)
        if rd.result:
            rd.confidence["result"] = 0.7

    # mode: the game's own wording; contract.normalize_mode maps it later
    if is_18v18(upper):
        rd.mode_text, rd.confidence["mode"] = "18v18", 0.9
    elif "COMPETITIVE" in upper or "RANKED" in upper:
        rd.mode_text, rd.confidence["mode"] = "Competitive", 0.9
    elif "QUICK MATCH" in upper or "QUICK PLAY" in upper:
        rd.mode_text, rd.confidence["mode"] = "Quick Play", 0.9

    hit = [mp for mp in NAMES["maps"] if norm(mp) in flat]
    if hit:
        rd.map, rd.confidence["map"] = max(hit, key=len), 0.85

    dm = re.search(r"(?:DURATION|MATCH TIME|TIME|LENGTH)\s*:?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?", upper)
    if dm:
        a, b, c = dm.groups()
        rd.duration_sec = int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)
        rd.confidence["durationSec"] = 0.85

    rm = re.search(r"REPLAY\s*ID\s*:?\s*([0-9OIlSB]{6,})", " ".join(w.text for w in ws), re.I)
    if rm:
        rd.replay_id = rm.group(1).translate(DIGIT_FIX)

    # player rows: lines with 4-10 numbers (an a/b/c K/D/A counts as 3)
    lines = _lines(ws)
    rows = [(ln, _tokens(ln)) for ln in lines]
    rows = [(ln, tk) for ln, tk in rows if 4 <= _count(tk) <= 10]
    if len(rows) < 2:
        rd.note = "couldn't find the player rows"
        return rd

    # your row: the one with your in-game name, else the one the game highlights (gold numbers)
    scored = sorted(((_name_match(ln, my_name), ln, tk) for ln, tk in rows), key=lambda x: -x[0]) if my_name else []
    if scored and scored[0][0] >= 0.75:
        score, mine, toks = scored[0]
        rd.confidence["row"] = round(score, 2)
    else:
        hs = sorted(((row_hilite(ln), ln, tk) for ln, tk in rows), key=lambda x: -x[0]) if row_hilite else []
        if hs and hs[0][0] >= HILITE_MIN and hs[0][0] - (hs[1][0] if len(hs) > 1 else 0.0) >= HILITE_LEAD:
            _s, mine, toks = hs[0]
            rd.confidence["row"] = 0.8
        else:
            rd.note = ("your name wasn't found on the scoreboard" if my_name else
                       "set my_name in local_cv.json so your own row can be found") + " (and no highlighted row was clear)"
            return rd

    # header: words between 0.4 and 4.5 row-heights above the first player row
    med_h = median(w.h for w in ws) or 1
    first_y = sum(w.cy for w in rows[0][0]) / len(rows[0][0])
    head = [w for w in ws if first_y - med_h * 6 < w.cy < first_y - med_h * 0.4]
    head_lines = _lines(head)
    cols: dict[str, float] = {}
    for hl in head_lines:
        i = 0
        while i < len(hl):
            two = (hl[i].text + " " + hl[i + 1].text).upper() if i + 1 < len(hl) else ""
            one = hl[i].text.upper()
            hit = None
            for label, fld in HEADERS:
                if " " in label and two.startswith(label):
                    hit = (fld, (hl[i].x + hl[i + 1].x + hl[i + 1].w) / 2, 2)
                    break
                if " " not in label and one.startswith(label):
                    hit = (fld, hl[i].cx, 1)
                    break
            if hit:
                cols.setdefault(hit[0], hit[1])
                i += hit[2]
            else:
                i += 1

    stats: dict[str, Any] = {}
    kda = next((t for t in toks if t[0] == "kda"), None)
    singles = [t for t in toks if t[0] == "num"]
    if kda:
        k, d, a, rep = kda[2]
        stats.update(kills=k, deaths=d, assists=a)
        for f in ("kills", "deaths", "assists"):
            rd.confidence[f] = 0.7 if rep else 0.9
        rest = [t for t in singles if t[1].cx > kda[1].cx]
    else:
        for f, t in zip(("kills", "deaths", "assists"), singles[:3]):
            stats[f] = t[2][0]
            rd.confidence[f] = 0.6 if t[2][1] else 0.8
        rest = singles[3:]
    tol = med_h * 6
    used: set[int] = set()
    for t in rest:
        if not cols:
            break
        fld = min(cols, key=lambda f: abs(cols[f] - t[1].cx))
        if abs(cols[fld] - t[1].cx) <= tol and fld not in stats:
            v, rep = t[2]
            stats[fld] = v
            rd.confidence[fld] = 0.7 if rep else 0.9
            used.add(id(t))
    if not any(f in cols for f in FALLBACK_ORDER):
        # damage / healing / blocked headers unreadable: the last three numbers left, in the game's usual order
        left = [t for t in rest if id(t) not in used]
        for fld, t in zip(FALLBACK_ORDER, left[-3:]):
            stats[fld] = t[2][0]
            rd.confidence[fld] = 0.5
    if "accuracy" in stats and not 0 <= stats["accuracy"] <= 100:
        stats.pop("accuracy")
    rd.stats = stats

    # hero: a hero name written in your row, else the one you set in local_cv.json
    row_text = " ".join(w.text for w in mine if not re.fullmatch(r"[\d,./Kk]+", w.text))
    h = find_hero(row_text) or next((find_hero(" ".join(w.text for w in ln)) for ln in head_lines if find_hero(" ".join(w.text for w in ln))), None)
    if h:
        rd.hero_name, rd.hero_id, rd.role = h["name"], h["id"], h.get("role")
        rd.confidence["hero"] = 0.85
    elif default_hero:
        dh = hero_by_id(default_hero) or find_hero(default_hero)
        if dh:
            rd.hero_name, rd.hero_id, rd.role = dh["name"], dh["id"], dh.get("role")
            rd.confidence["hero"] = 0.4
    return rd
