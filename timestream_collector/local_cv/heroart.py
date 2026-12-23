"""Which hero is that picture? The scoreboard and the kill feed draw the same hero art: a wide strip on the
scoreboard, and a window of it, half as big, in the kill feed. This compares a picture with labelled ones by
normalized correlation, a few pixels either way.

A set of labelled pictures comes with the tool (data\\heroart.npz, made by tools\\pack_art.py); your own captures
(calibration\\art\\strip\\<hero>.<n>.png and art\\feed\\<hero>.<n>.png, git-ignored) are used instead when you have
them: pixels of the game's hero art, no names. Skins change the art, so a hero can
have many. A picture nothing matches clearly is None, never a guess, and the live reader keeps its art in
state\\unknown_art\\ so it can be labelled once."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .digits import resize

BLUR = 5

STRIP_W, STRIP_H = 80, 20            # scoreboard strip: 160 x 40 layout units at half size
STRIP_CX, STRIP_UW, STRIP_UH = -655, 160, 40
FEED_W, FEED_H = 34, 20              # the kill feed's window of that strip, in layout units
FEED_IN_STRIP = 13                   # where that window starts inside the half-size strip
FEED_PAD = (4, 2)                    # margin kept around feed templates
MIN_STRIP, MIN_FEED, LEAD = 0.52, 0.52, 0.12   # measured: the right hero 0.59-0.95, the best wrong one <= 0.40


def detail(a: np.ndarray, r: int = BLUR) -> np.ndarray:
    """The picture minus a blurred copy: flat background (purple for your team, red for theirs, the scene behind the
    kill feed) disappears, and what is left is the drawing."""
    a = a[..., :3].astype(np.float32)
    n = 2 * r + 1
    p = np.pad(a, ((r + 1, r), (r + 1, r), (0, 0)), mode="edge").cumsum(0).cumsum(1)
    return a - (p[n:, n:] - p[:-n, n:] - p[n:, :-n] + p[:-n, :-n]) / (n * n)


def unit(v: np.ndarray) -> np.ndarray:
    v = v.reshape(len(v), -1).astype(np.float32)
    v = v - v.mean(1, keepdims=True)
    return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1.0)


def shifts(a: np.ndarray, w: int, h: int, rx: int, ry: int, x0: int, y0: int) -> np.ndarray:
    """Every w x h window of `a` whose corner is within rx, ry of (x0, y0)."""
    H, W = a.shape[:2]
    out = [a[y:y + h, x:x + w] for y in range(max(0, y0 - ry), min(H - h, y0 + ry) + 1)
           for x in range(max(0, x0 - rx), min(W - w, x0 + rx) + 1)]
    return np.stack(out) if out else np.zeros((0, h, w, 3), np.float32)


class HeroArt:
    def __init__(self):
        self.strip_ids: list[str] = []
        self.feed_ids: list[str] = []
        self._s: list[np.ndarray] = []
        self._f: list[np.ndarray] = []
        self._S = self._F = None

    @classmethod
    def load(cls, root: Path, hero_id) -> "HeroArt":
        """root\\strip and root\\feed; hero_id(name) -> ID or None."""
        a = cls()
        a.add_from(root, hero_id)
        return a

    def add_from(self, root: Path, hero_id) -> None:
        from . import pngio
        for kind in ("strip", "feed"):
            for f in sorted((Path(root) / kind).glob("*.png")):
                hid = hero_id(f.name.split(".")[0])
                if hid:
                    fr = pngio.read(f)
                    self.add(kind, hid, np.frombuffer(fr.bgra, np.uint8).reshape(fr.height, fr.width, 4)[..., :3])

    def add_packed(self, file: Path) -> None:
        """The set that comes with the tool."""
        with np.load(file) as z:
            for kind in ("strip", "feed"):
                for hid, a in zip(z[kind + "_ids"].tolist(), z[kind]):
                    self.add(kind, hid, a)

    def add(self, kind: str, hid: str, bgr: np.ndarray) -> None:
        if kind == "strip":
            self.strip_ids.append(hid)
            self._s.append(detail(resize(bgr, STRIP_W, STRIP_H)))
            self._S = self._F = None
        else:
            px, py = FEED_PAD
            a = detail(resize(bgr, FEED_W + 2 * px, FEED_H + 2 * py))
            self.feed_ids.append(hid)
            self._f.append(a[py:py + FEED_H, px:px + FEED_W])
            self._F = None

    @property
    def heroes(self) -> set[str]:
        return set(self.strip_ids) | set(self.feed_ids)

    def _mats(self):
        if self._S is None:
            self._S = unit(np.stack([s[2:-2, 6:-6] for s in self._s])) if self._s else np.zeros((0, 1), np.float32)
        if self._F is None:   # strips give the kill feed's window for free
            w = [*self._f, *(s[:, FEED_IN_STRIP:FEED_IN_STRIP + FEED_W] for s in self._s)]
            self._F = unit(np.stack(w)) if w else np.zeros((0, 1), np.float32)
            self._Fids = [*self.feed_ids, *self.strip_ids]
        return self._S, self._F

    @staticmethod
    def _best(ids: list[str], sc: np.ndarray) -> list[tuple[float, str]]:
        top: dict[str, float] = {}
        for h, s in zip(ids, sc.tolist()):
            top[h] = max(top.get(h, -1.0), s)
        return sorted(((s, h) for h, s in top.items()), reverse=True)

    @staticmethod
    def _pick(sc: list[tuple[float, str]], floor: float) -> tuple[str | None, float]:
        if not sc:
            return None, 0.0
        s, h = sc[0]
        ok = s >= floor and s - (sc[1][0] if len(sc) > 1 else 0.0) >= LEAD
        return (h if ok else None), round(max(0.0, s), 2)

    def strip_scores(self, strip: np.ndarray) -> list[tuple[float, str]]:
        S, F = self._mats()
        strip = detail(strip)
        out: list[tuple[float, str]] = []
        if len(S):
            w = unit(shifts(strip, STRIP_W - 12, STRIP_H - 4, 3, 2, 6, 2))
            out += self._best(self.strip_ids, (w @ S.T).max(0))
        if len(F):
            pad = np.pad(strip, ((3, 3), (0, 0), (0, 0)), mode="edge")
            w = unit(shifts(pad, FEED_W, FEED_H, 4, 3, FEED_IN_STRIP, 3))
            out += self._best(self._Fids, (w @ F.T).max(0) - 0.02)
        top: dict[str, float] = {}
        for s, h in out:
            top[h] = max(top.get(h, -1.0), s)
        return sorted(((s, h) for h, s in top.items()), reverse=True)

    def match_strip(self, strip: np.ndarray) -> tuple[str | None, float]:
        return self._pick(self.strip_scores(strip), MIN_STRIP)

    def feed_scores(self, crop: np.ndarray, x0: int, y0: int, rx: int = 4, ry: int = 4) -> list[tuple[float, str]]:
        _S, F = self._mats()
        if not len(F):
            return []
        w = unit(shifts(detail(crop), FEED_W, FEED_H, rx, ry, x0, y0))
        return self._best(self._Fids, (w @ F.T).max(0)) if len(w) else []

    def match_feed(self, crop: np.ndarray, x0: int, y0: int, rx: int = 4, ry: int = 4) -> tuple[str | None, float]:
        return self._pick(self.feed_scores(crop, x0, y0, rx, ry), MIN_FEED)

    def find_feed(self, band: np.ndarray, y0: int, ry: int = 3) -> tuple[int, float] | None:
        """(x, score) of the best hero picture anywhere along a kill-feed row, or None: where the killer's portrait is
        when OCR missed the names."""
        _S, F = self._mats()
        n = band.shape[1] - FEED_W
        if not len(F) or n < 1:
            return None
        d, best = detail(band), (0, -1.0)
        for y in range(max(0, y0 - ry), min(band.shape[0] - FEED_H, y0 + ry) + 1, 2):
            w = unit(np.stack([d[y:y + FEED_H, x:x + FEED_W] for x in range(0, n, 2)]))
            m = (w @ F.T).max(1)
            i = int(m.argmax())
            if m[i] > best[1]:
                best = (i * 2, float(m[i]))
        return best if best[1] >= MIN_FEED else None


def feed_vs_strips(crop: np.ndarray, strips: list[np.ndarray], x0: int, y0: int, rx: int = 4, ry: int = 4) -> np.ndarray:
    """How well a kill-feed picture matches each scoreboard strip (0..1 each): this ties a kill to a scoreboard row,
    with no names, and works for a skin nobody has labelled."""
    w = unit(shifts(detail(crop), FEED_W, FEED_H, rx, ry, x0, y0))
    t = []
    for s in strips:
        p = np.pad(detail(s), ((2, 2), (0, 0), (0, 0)), mode="edge")
        t.append(unit(shifts(p, FEED_W, FEED_H, 5, 2, FEED_IN_STRIP, 2)))
    return np.array([float((w @ q.T).max()) if len(w) and len(q) else 0.0 for q in t])
