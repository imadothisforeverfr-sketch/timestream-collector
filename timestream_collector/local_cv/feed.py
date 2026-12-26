"""The whole kill feed of the current HUD: who killed whom as teams and heroes, never names.

A row is [killer's portrait][killer's name][weapon][victim's name][victim's portrait], right-aligned, newest on top.
The names are found by OCR only to know where the two portraits are, and are compared with each other in memory to
tell rows and players apart while the match runs. What leaves this module is teams, hero IDs, times and row numbers of
the end scoreboard. The victim's portrait always sits in the same few places, so a row whose name OCR missed is still
found by its picture."""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field

import numpy as np

from . import abilityart
from .digits import resize
from .heroart import HeroArt, detail, feed_vs_strips, unit, FEED_H, FEED_W
from .parse import Word, _lines, norm

CROP_W, CROP_H, WIN_X, WIN_Y = 68, 40, 22, 9      # a portrait crop in layout units, and where its picture sits
NAME_H = (9, 34)                                  # name text height, in layout units (OCR boxes vary)
GAP = 25                                          # the weapon icon between the names is wider than this
NAME_RIGHT = 94                                   # the victim's name ends this far from the window's right edge
SLOT_Y, SLOT_DY, SLOTS = 48, 39, 5                # rows from the top
BY_SLACK = 12                                     # the killer's picture is looked for this far to both sides
SAME_ART = 0.62                                   # one portrait seen twice (the same skin of the same hero)
DEAD_SEC = 9.0                                    # nobody dies twice within this
REPLAY_SEC = 20.0                                 # the replay after your death shows rows again this long after them
GONE_SEC = 3.0
ROW_SEC = 5.0                                     # a row stays on screen about this long


@dataclass
class Row:
    y: float
    by_team: str | None                 # "ally" / "enemy"
    of_team: str
    by_art: np.ndarray | None           # portrait crops, in memory only
    of_art: np.ndarray
    by_text: str = ""                   # in memory only, to tell players apart
    of_text: str = ""
    mine: str | None = None             # the game's white highlight: "kill" / "death"
    weak: bool = False                  # found by its colours alone: counts once a second look agrees
    band: np.ndarray | None = None      # your own rows, and the enemy's kills, when asked for: the strip with the icon, in memory only


@dataclass
class Kill:
    t: float
    last: float
    row: Row
    by_hero: str | None = None
    of_hero: str | None = None
    by_conf: float = 0.0
    of_conf: float = 0.0
    seen: int = 1
    bands: list = field(default_factory=list)   # the last strips of the row (abilityart)
    tab: bool = False                   # from two looks at the Tab scoreboard: the time is about right, not exact


def hue(a: np.ndarray) -> str | None:
    """'ally' (purple) or 'enemy' (red) from the coloured pixels of a BGR patch."""
    p = a.reshape(-1, a.shape[-1])[:, :3].astype(int)
    b, g, r = p[:, 0], p[:, 1], p[:, 2]
    red = int(((r > b + 50) & (r > g + 40)).sum())
    pur = int(((b > r + 10) & (b > g + 30)).sum())
    need = max(6, len(p) * 0.03)
    return "enemy" if red > 2 * pur and red > need else "ally" if pur > 2 * red and pur > need else None


def _has(a: np.ndarray, team: str | None, share: float = 0.04) -> bool:
    """Is there a pill or a name of that team's colour in the patch?"""
    p = a.reshape(-1, a.shape[-1])[:, :3].astype(int)
    b, g, r = p[:, 0], p[:, 1], p[:, 2]
    hit = (r > b + 50) & (r > g + 40) if team == "enemy" else (b > r + 10) & (b > g + 30)
    return bool(len(p)) and float(hit.mean()) >= share


def white(a: np.ndarray) -> float:
    return float((a[..., :3].min(-1) > 200).mean()) if a.size else 0.0


def own_bar(px: np.ndarray, y: float, W: int, s: float) -> str | None:
    """"kill" / "death" when the slot at y units holds one of your rows: the only ones on a white bar. Windows' OCR often
    leaves its dark letters out. The bar is white between the victim's name and the weapon, with the scene above and below it."""
    x0, x1 = int(W - 200 * s), int(W - (NAME_RIGHT + 2) * s)
    if y - 19 < 0 or int((y + 19) * s) >= px.shape[0]:
        return None
    lit = lambda d: white(px[int((y + d) * s):int((y + d) * s) + 1, x0:x1])   # noqa: E731
    if max(lit(d) for d in range(-12, -6)) < 0.6 or max(lit(d) for d in range(7, 12)) < 0.6 or max(lit(d) for d in (-18, -16, 15, 17)) > 0.25:
        return None
    ya, yb = int((y - 9) * s), int((y + 9) * s) + 1
    of = hue(px[ya:yb, x0:x1])
    if of is None or not _has(px[ya:yb, int(W - 470 * s):x0], _other(of), 0.01):
        return None
    return "kill" if of == "enemy" else "death"


def busy(px: np.ndarray) -> bool:
    """Could there be a kill feed row? Colours only, no reading: cheap enough for the whole match."""
    H, W = px.shape[:2]
    s = min(W / 1920, H / 1080)
    for k in range(SLOTS):
        y = SLOT_Y + SLOT_DY * k
        ya, yb = int((y - 9) * s), int((y + 9) * s) + 1
        of = hue(px[ya:yb, int(W - 150 * s):int(W - (NAME_RIGHT + 2) * s)])
        if of and _has(px[ya:yb, int(W - 470 * s):int(W - 150 * s)], _other(of)) or own_bar(px, y, W, s):
            return True
    return False


def _other(team: str | None) -> str | None:
    return {"ally": "enemy", "enemy": "ally"}.get(team or "")


def _crop(px: np.ndarray, x0: float, cy: float, s: float) -> np.ndarray | None:
    """CROP_W x CROP_H units with its left edge at x0 (pixels), centred on cy."""
    H, W = px.shape[:2]
    a, b = int(round(x0)), int(round(cy - CROP_H / 2 * s))
    c, d = a + int(round(CROP_W * s)), b + int(round(CROP_H * s))
    if b < 0 or d > H or a < 0 or c > W:
        return None
    return resize(px[b:d, a:c], CROP_W, CROP_H)


def rows(px: np.ndarray, words: list, art: HeroArt | None = None, icons: bool = False) -> list[Row]:
    """Kill-feed rows in a frame (BGR pixels), from the OCR words of the top right corner (frame pixels).
    icons: also keep the strip of your own rows and the enemy's kills, to read the ability from."""
    H, W = px.shape[:2]
    s = min(W / 1920, H / 1080)
    ws = [w if isinstance(w, Word) else Word.of(w) for w in words]
    ws = [w for w in ws if w.x > W - 560 * s and w.cy < 215 * s and NAME_H[0] * s <= w.h <= NAME_H[1] * s and norm(w.text)]
    out: list[Row] = []
    skip: list[float] = []              # a row that isn't a kill: a revive is one team on both sides
    for ln in _lines(ws):
        if len(ln) < 2:
            continue
        gap, i = max((ln[i + 1].x - ln[i].x - ln[i].w, i) for i in range(len(ln) - 1))
        if gap < GAP * s:
            continue
        left, right = ln[:i + 1], ln[i + 1:]
        x0, x1 = left[0].x, right[-1].x + right[-1].w
        if abs(W - x1 - NAME_RIGHT * s) > 30 * s:
            continue
        cy = (min(q.y for q in ln) + max(q.y + q.h for q in ln)) / 2
        ya, yb = int(cy - 9 * s), int(cy + 9 * s) + 1
        pl, pr = px[ya:yb, int(x0):int(left[-1].x + left[-1].w)], px[ya:yb, int(right[0].x):int(x1)]
        by, of = hue(pl), hue(pr)
        of = of or _other(by)
        by = by or _other(of)
        if of is None or by == of:
            skip.append(cy / s)
            continue
        a = _crop(px, x0 - 64 * s, cy, s)
        b = _crop(px, x1 - 4 * s, cy, s)
        if b is None:
            continue
        mine = None
        if white(px[ya:yb, int(x0):int(x1)]) >= 0.25:
            mine = "kill" if of == "enemy" else "death"
        out.append(Row(cy / s, by, of, a, b[:, ::-1], norm("".join(w.text for w in left)), norm("".join(w.text for w in right)), mine))
    if art is not None and art.heroes:
        for k in range(SLOTS):
            y = SLOT_Y + SLOT_DY * k
            if any(abs(q - y) < SLOT_DY * 0.7 for q in (*skip, *(r.y for r in out))):
                continue
            ya, yb = int((y - 9) * s), int((y + 9) * s) + 1
            pill = px[ya:yb, int(W - 150 * s):int(W - (NAME_RIGHT + 2) * s)]
            of, bar = hue(pill), own_bar(px, y, W, s)
            if bar:
                of = "enemy" if bar == "kill" else "ally"
            elif of is None or not _has(px[ya:yb, int(W - 470 * s):int(W - 150 * s)], _other(of)):
                continue
            b = _crop(px, W - (NAME_RIGHT + 4) * s, y * s, s)
            if b is None:
                continue
            hid, conf = art.match_feed(b[:, ::-1], WIN_X, WIN_Y)
            if hid and conf >= 0.6 or bar:
                mine = bar
                if white(pill) >= 0.25:
                    mine = "kill" if of == "enemy" else "death"
                a, xl = None, W - 520 * s
                band = px[int((y - CROP_H / 2) * s):int((y + CROP_H / 2) * s), int(xl):int(W - 210 * s)]
                hit = art.find_feed(resize(band, 310, CROP_H), WIN_Y) if not mine else None
                if hit:
                    a = _crop(px, xl + (hit[0] - WIN_X) * s, y * s, s)
                out.append(Row(y, _other(of), of, a, b[:, ::-1], "", "", mine, not (hid and conf >= 0.6)))
    for r in out if icons else ():
        if r.mine or r.by_team == "enemy":     # your death isn't always on a white bar
            r.band = abilityart.band(px, r.y, s)
    return sorted(out, key=lambda r: r.y)


def same_art(a: np.ndarray | None, b: np.ndarray | None) -> float:
    if a is None or b is None:
        return 0.0
    da, db = detail(a), detail(b)
    u = unit(db[None, WIN_Y:WIN_Y + FEED_H, WIN_X:WIN_X + FEED_W])
    w = np.stack([da[y:y + FEED_H, x:x + FEED_W] for y in range(WIN_Y - 3, WIN_Y + 4) for x in range(WIN_X - 3, WIN_X + 4)])
    return float((unit(w) @ u.T).max())


def alike(a: str, b: str, at: float = 0.6) -> bool:
    return bool(a and b) and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= at)


class KillFeed:
    """Feed it every poll's rows; it keeps one Kill per row the game showed."""

    def __init__(self, art: HeroArt | None = None):
        self.art = art
        self.kills: list[Kill] = []

    def feed(self, t: float, rs: list[Row]) -> list[Kill]:
        new = []
        for r in rs:
            if self._mirrored(t, r):
                continue
            k = self._known(t, r)
            if k is None:
                k = Kill(t, t, r)
                self.kills.append(k)
                new.append(k)
            else:
                k.last = t
                k.seen += 1
                if k.row.by_art is None and r.by_art is not None:
                    r.mine, r.weak = r.mine or k.row.mine, r.weak and k.row.weak
                    k.row = r
                k.row.mine = k.row.mine or r.mine
                k.row.weak = k.row.weak and r.weak
            self._heroes(k, r)
            if r.band is not None:
                k.bands = [*k.bands, r.band][-abilityart.KEEP:]
        return new

    def _heroes(self, k: Kill, r: Row) -> None:
        if self.art is None:
            return
        for side, crop in (("by", r.by_art), ("of", r.of_art)):
            if crop is not None and getattr(k, side + "_conf") < 0.8:
                hid, conf = self.art.match_feed(crop, WIN_X, WIN_Y)
                if not hid and side == "by":        # placed by where OCR saw the name begin, which can be a letter off
                    hid, conf = self.art.match_feed(crop, WIN_X, WIN_Y, BY_SLACK)
                if hid and conf > getattr(k, side + "_conf"):
                    setattr(k, side + "_hero", hid)
                    setattr(k, side + "_conf", conf)

    def _known(self, t: float, r: Row) -> Kill | None:
        """The same victim (picture or name) on the same team moments ago is the same row still on screen."""
        for k in reversed(self.kills):
            if t - k.last > DEAD_SEC:
                continue
            if t - k.t > DEAD_SEC and t - k.last > GONE_SEC:
                continue
            if k.row.of_team != r.of_team:
                continue
            if alike(k.row.of_text, r.of_text, 0.7) or same_art(k.row.of_art, r.of_art) >= SAME_ART:
                return k
        return None

    def _mirrored(self, t: float, r: Row) -> bool:
        """A row whose two names were just there with the teams the other way round: the replay after your death, with its
        label not up yet or gone already. The same pictures alone say nothing, both teams can have both heroes."""
        return len(r.by_text) >= 4 and len(r.of_text) >= 4 and any(
            t - k.last <= REPLAY_SEC and k.row.of_team != r.of_team and len(k.row.by_text) >= 4 and len(k.row.of_text) >= 4
            and alike(k.row.by_text, r.by_text, 0.8) and alike(k.row.of_text, r.of_text, 0.8) for k in self.kills[-30:])

    # ---- at the end of the match: which scoreboard row was it?
    def link(self, board) -> list[tuple[int, int]]:
        """(killer row, victim row) per kill, -1 = not known. By picture first; a player whose picture changed (another
        hero or skin) by the name OCR read for them in rows already tied, in memory only."""
        got = [[-1, -1] for _ in self.kills]
        texts: dict[int, list[str]] = {}
        for n, k in enumerate(self.kills):
            for j, (team, crop, text, hero) in enumerate(((k.row.by_team, k.row.by_art, k.row.by_text, k.by_hero),
                                                          (k.row.of_team, k.row.of_art, k.row.of_text, k.of_hero))):
                idx = [i for i, r in enumerate(board.rows) if r.team == (0 if team == "ally" else 1)]
                if hero:
                    hit = [i for i in idx if board.rows[i].hero_id == hero]
                    if len(hit) == 1:
                        got[n][j] = hit[0]
                if got[n][j] < 0 and crop is not None and all(board.rows[i].strip is not None for i in idx):
                    sc = feed_vs_strips(crop, [board.rows[i].strip for i in idx], WIN_X, WIN_Y)
                    o = np.argsort(-sc)
                    if len(sc) > 1 and sc[o[0]] >= 0.55 and sc[o[0]] - sc[o[1]] >= 0.12:
                        got[n][j] = idx[int(o[0])]
                if got[n][j] >= 0 and len(text) >= 3:
                    texts.setdefault(got[n][j], []).append(text)
        for n, k in enumerate(self.kills):
            for j, (team, text) in enumerate(((k.row.by_team, k.row.by_text), (k.row.of_team, k.row.of_text))):
                if got[n][j] >= 0 or len(text) < 3:
                    continue
                sc = sorted(((max(difflib.SequenceMatcher(None, text, x).ratio() for x in v), i) for i, v in texts.items()
                             if board.rows[i].team == (0 if team == "ally" else 1)), reverse=True)
                if sc and sc[0][0] >= 0.75 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 0.15):
                    got[n][j] = sc[0][1]
        return [tuple(g) for g in got]

    def settle(self, board) -> list[tuple["Kill", int, int]]:
        """Every kill once, with its scoreboard rows: a row first seen while it slid in or behind an effect can have been
        counted twice, which shows once both sightings are the same victim moments apart."""
        out: list[tuple[Kill, int, int]] = []
        for k, (a, b) in zip(self.kills, self.link(board) if board else [(-1, -1)] * len(self.kills)):
            if k.row.weak and k.seen < 2:
                continue
            twin = next((i for i, (q, x, y) in enumerate(out) if k.t - q.last <= DEAD_SEC and k.t - q.t <= DEAD_SEC + 3
                         and q.row.of_team == k.row.of_team and self._twin(q, x, y, k, a, b)), None)
            if twin is None:
                out.append((k, a, b))
                continue
            q, x, y = out[twin]
            for f in ("by", "of"):
                if getattr(k, f + "_conf") > getattr(q, f + "_conf"):
                    setattr(q, f + "_hero", getattr(k, f + "_hero"))
                    setattr(q, f + "_conf", getattr(k, f + "_conf"))
            q.row.mine = q.row.mine or k.row.mine
            q.bands = (q.bands + k.bands)[-abilityart.KEEP:]
            q.seen += k.seen
            q.last = k.last
            out[twin] = (q, x if x >= 0 else a, y if y >= 0 else b)
        return out

    @staticmethod
    def _twin(q: "Kill", x: int, y: int, k: "Kill", a: int, b: int) -> bool:
        if y >= 0 and b >= 0:
            return y == b
        if q.of_hero and k.of_hero:
            return q.of_hero == k.of_hero
        same_killer = (x >= 0 and x == a) or bool(q.by_hero and q.by_hero == k.by_hero)
        ta, tb = q.row.of_text, k.row.of_text
        if len(ta) >= 4 and len(tb) >= 4 and not alike(ta, tb):
            return False
        return same_killer and min(q.seen, k.seen) == 1      # one glimpse with nothing to say who died


def one_side(kills: list[tuple["Kill", int, int]], board) -> list[tuple["Kill", int, int]]:
    """The kills (KillFeed.settle) without a row that one look gave to the wrong team: the same victim a second time, on the
    other side, while the row was still up. The hero being only on the other team, with the same killer, says so by itself;
    with the hero on both teams, or a killer nobody read, only a side with more deaths than the scoreboard counts does."""
    if board is None:
        return kills
    num = {"ally": 0, "enemy": 1}
    has = lambda team, hero: any(r.team == num[team] and r.hero_id == hero for r in board.rows)   # noqa: E731
    gone: set[int] = set()

    def twin(n: int, killer: bool = False) -> bool:
        k = kills[n][0]
        return any(i not in gone and q.row.of_team != k.row.of_team and abs(q.t - k.t) <= ROW_SEC and q.of_hero == k.of_hero
                   and (not killer or q.by_hero == k.by_hero) for i, (q, _a, _b) in enumerate(kills))

    for n, (k, _a, b) in enumerate(kills):
        if b < 0 and k.of_hero and k.by_hero and has(_other(k.row.of_team), k.of_hero) and not has(k.row.of_team, k.of_hero) and twin(n, True):
            gone.add(n)
    for team in num:
        died = [r.stats.get("deaths") for r in board.rows if r.team == num[team]]
        if not died or None in died:
            continue
        mine = [n for n, (k, _a, _b) in enumerate(kills) if k.row.of_team == team and n not in gone]
        extra = len(mine) - sum(died)
        for n in sorted(mine, key=lambda i: (kills[i][2] >= 0, bool(kills[i][0].by_hero))):      # the least known first
            k, _a, b = kills[n]
            if extra <= 0:
                break
            over = b < 0 or sum(1 for i in mine if i not in gone and kills[i][2] == b) > board.rows[b].stats["deaths"]
            if k.of_hero and over and twin(n):
                gone.add(n)
                extra -= 1
    return [x for n, x in enumerate(kills) if n not in gone]


__all__ = ["Row", "Kill", "KillFeed", "rows", "hue", "one_side"]
