"""Which ability got that kill? The kill feed draws the ability's icon between the two names, in the killer's team
colour. The killer's hero is known by then, so only that hero's few icons are compared: normalized correlation of the
icon's shape with the row, at the sizes the feed uses.

The shapes come with the tool (data\\abilityart.npz, made by tools\\pack_abilities.py from the icons on the official
hero pages). Some weapons have a second look those pages don't show, or don't show well: data\\abilityseen.npz holds the ones
seen in the user's own clips, cut out at the feed's size (the icon only, never a name), each checked against what the player
was holding. An icon nothing matches clearly is None, never a guess.
Only your own kills and deaths are named. The strip of a row can hold names, so it stays in memory."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .digits import resize

BAND_L, BAND_R, BAND_H = 520, 90, 28      # the part of a row that is kept, in layout units from the window's right edge
BAND_W = BAND_L - BAND_R
SIZES = (0.36, 0.40, 0.44, 0.48, 0.52, 0.56, 0.60, 0.68)    # size of the feed's icon against the pages' picture
FLOOR, LEAD = 0.62, 0.10                  # measured on the user's clips, see docs\\TECHNICAL.md
FLAT = 60.0                               # a stretch with less colour in it than this scores low: there is nothing drawn
FW, FH = 512, 64
KEEP = 6                                  # strips kept per kill


def band(px: np.ndarray, y: float, s: float) -> np.ndarray | None:
    """The strip of the row at y (layout units) of a frame, BGR, BAND_W x BAND_H."""
    H, W = px.shape[:2]
    a, b = int((y - BAND_H / 2) * s), int((y + BAND_H / 2) * s)
    if a < 0 or b > H or W < BAND_L * s:
        return None
    return resize(px[a:b, int(W - BAND_L * s):int(W - BAND_R * s), :3], BAND_W, BAND_H).clip(0, 255).astype(np.uint8)


def ink(b: np.ndarray, team: str) -> np.ndarray:
    """How much of the team's colour each pixel has: the same on the white bar and on a dark row."""
    b = b.astype(np.float32)
    B, G, R = b[..., 0], b[..., 1], b[..., 2]
    return np.clip(R - np.maximum(G, B) * 0.9 if team == "enemy" else B - G, 0, None)


class AbilityArt:
    def __init__(self):
        self.shapes: dict[str, list[tuple[str, np.ndarray, tuple]]] = {}     # hero ID -> [(ability, its shape 0..255, sizes to try)]
        self._t: dict[str, list[tuple[str, np.ndarray, np.ndarray, float]]] = {}

    @classmethod
    def packed(cls, file: Path, seen: Path | None = None) -> "AbilityArt":
        """The icons in file, and with seen also the looks cut out of the feed."""
        a = cls()
        for f, sizes in ((file, SIZES), (seen, (1.0,))):
            if f is None or not f.exists() and f is seen:
                continue
            with np.load(f) as z:
                for hid, name, (h, w), m in zip(z["ids"].tolist(), z["names"].tolist(), z["sizes"].tolist(), z["shapes"]):
                    a.add(hid, name, m[:h, :w], sizes)
        return a

    def add(self, hid: str, name: str, shape: np.ndarray, sizes: tuple = SIZES) -> None:
        self.shapes.setdefault(hid, []).append((name, shape.astype(np.float32), sizes))
        self._t.pop(hid, None)

    def _templates(self, hid: str) -> list:
        if hid not in self._t:
            out = []
            for name, m, sizes in self.shapes.get(hid, []):
                rgb = np.repeat(m[..., None], 3, 2)
                for f in sizes:
                    t = np.pad(resize(rgb, max(4, round(m.shape[1] * f)), max(4, round(m.shape[0] * f)))[..., 0], ((1, 1), (3, 3)))
                    t = t - t.mean()
                    out.append((name, t, np.conj(np.fft.rfft2(t, (FH, FW))), float(np.linalg.norm(t))))
            self._t[hid] = out
        return self._t[hid]

    def scores(self, bands: list[np.ndarray], team: str, hid: str) -> list[tuple[float, str]]:
        """[(score, ability)] best first, from the strips of one kill."""
        if not bands or hid not in self.shapes:
            return []
        c = np.pad(np.median([ink(b, team) for b in bands], 0), ((3, 3), (0, 0))).astype(np.float64)
        H, W = c.shape
        F = np.fft.rfft2(c, (FH, FW))
        one, two = (np.pad(x, ((1, 0), (1, 0))).cumsum(0).cumsum(1) for x in (c, c * c))
        top: dict[str, float] = {}
        for name, t, T, n in self._templates(hid):
            h, w = t.shape
            if h > H or w > W or not n:
                continue
            box = lambda q: q[h:, w:] - q[:-h, w:] - q[h:, :-w] + q[:-h, :-w]   # noqa: B023, E731
            num = np.fft.irfft2(F * T, (FH, FW))[:H - h + 1, :W - w + 1]
            sd = np.sqrt(np.clip(box(two) - box(one) ** 2 / (h * w), 0, None))
            top[name] = max(top.get(name, -1.0), float((num / ((sd + FLAT) * n)).max()))
        return sorted(((s, a) for a, s in top.items()), reverse=True)

    def match(self, bands: list[np.ndarray], team: str, hid: str | None) -> tuple[str | None, float]:
        sc = self.scores(bands, team, hid) if hid else []
        if not sc:
            return None, 0.0
        lead = sc[0][0] - (sc[1][0] if len(sc) > 1 else 0.0)
        return (sc[0][1] if sc[0][0] >= FLOOR and lead >= LEAD else None), round(max(0.0, sc[0][0]), 2)
