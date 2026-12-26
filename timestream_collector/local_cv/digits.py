"""Reads the numbers in one scoreboard cell by shape, for the cells Windows OCR leaves out (single digits, and your own
gold-on-lilac row). The scoreboard's digits all have the same width and each cell is centred, so a number of n digits
can only sit in one place: every n is tried, each slot is compared with ten digit shapes, and the reading that explains
the whole cell wins. A cell nothing explains well reads None, never a guess.

The shapes (digits.npz) are averages of the digits on the scoreboard, two weights; no picture, name or player data."""
from __future__ import annotations

from pathlib import Path

import numpy as np

K = 2.0                         # cell pixels per layout unit (1 unit = 1 pixel on a 1920x1080 screen)
CELL_H = 30                     # cell height in units
ADV, COMMA, PCT = 8.9, 4.2, 13.5   # widths in units: a digit, a thousands comma, the % sign
TW, TH, MID = 18, 32, 28        # digit window in cell pixels, and the text's centre line
PAD = 24
MIN_DIGIT, MIN_CELL = 0.5, 0.5
MIN_LEAD = 0.03                 # a digit this close to another one isn't clear

_T: dict | None = None


def shapes() -> dict:
    global _T
    if _T is None:
        with np.load(Path(__file__).with_name("digits.npz")) as z:
            _T = {k: z[k].astype(np.float32) / 255 for k in ("bold", "regular", "clock")}
    return _T


def resize(a: np.ndarray, w: int, h: int) -> np.ndarray:
    """Bilinear resize of an h x w x c float array."""
    H, W = a.shape[:2]
    ys = np.clip((np.arange(h) + 0.5) * H / h - 0.5, 0, H - 1)
    xs = np.clip((np.arange(w) + 0.5) * W / w - 0.5, 0, W - 1)
    y0, x0 = ys.astype(int), xs.astype(int)
    y1, x1 = np.minimum(y0 + 1, H - 1), np.minimum(x0 + 1, W - 1)
    fy, fx = (ys - y0)[:, None, None], (xs - x0)[None, :, None]
    a = a.astype(np.float32)
    r0, r1 = a[y0], a[y1]
    return (r0[:, x0] * (1 - fx) + r0[:, x1] * fx) * (1 - fy) + (r1[:, x0] * (1 - fx) + r1[:, x1] * fx) * fy


def _box(a: np.ndarray, r: int) -> np.ndarray:
    """Mean of the (2r+1) x (2r+1) square around each pixel."""
    p = np.pad(a, r + 1, mode="edge").cumsum(0).cumsum(1)
    n = 2 * r + 1
    return ((p[n:, n:] - p[:-n, n:] - p[n:, :-n] + p[:-n, :-n]) / (n * n))[:a.shape[0], :a.shape[1]]


def ink_local(rgb: np.ndarray, w_units: float) -> np.ndarray:
    """Like ink(), for white text over a scene that shows through: brighter than its own surroundings."""
    a = resize(rgb, int(w_units * K), int(CELL_H * K)).mean(2)
    d = np.clip(a - _box(a, 13), 0, None)
    return np.clip(d / max(float(np.percentile(d, 97)), 25.0), 0, 1)


def ink(rgb: np.ndarray, w_units: float) -> np.ndarray:
    """0..1 how much each pixel differs from the cell's background, at K pixels per unit."""
    a = resize(rgb, int(w_units * K), int(CELL_H * K))
    bg = np.median(a.reshape(-1, 3), 0)
    d = np.abs(a - bg).sum(2)
    hi = float(np.percentile(d, 98))
    return np.clip(d / max(hi, 60.0) * 1.15 - 0.1, 0, 1)


def ink_gold(rgb: np.ndarray, w_units: float) -> np.ndarray:
    """Like ink(), for your own row: gold has more red and green than blue, the lilac behind it far less, whatever shows through."""
    a = resize(rgb, int(w_units * K), int(CELL_H * K))
    d = np.minimum(a[..., 1], a[..., 2]) - a[..., 0]
    lo, hi = float(np.median(d)), float(np.percentile(d, 98))
    return np.clip((d - lo) / max(hi - lo, 50.0) * 1.15 - 0.1, 0, 1)


def read_gold(rgb: np.ndarray, w_units: float, weight: str = "regular", pct: bool = False, nmax: int = 6) -> tuple[int | None, float]:
    """A number of your own row, read three ways: what two of them agree on is sure; one alone against the others is not."""
    got = [read(f(rgb, w_units), weight, pct, nmax) for f in (ink_gold, ink, ink_local)]
    votes: dict[int, list[float]] = {}
    for v, q in got:
        if v is not None:
            votes.setdefault(v, []).append(q)
    if not votes:
        return None, max(q for _v, q in got)
    top = sorted(votes.items(), key=lambda x: (-len(x[1]), -max(x[1])))
    v, qs = top[0]
    if len(top) == 1:
        return v, max(qs)
    if len(qs) < 2 and max(qs) - max(top[1][1]) < 0.08:
        return None, round(max(qs) - 0.4, 2)
    return v, round(max(qs) * len(qs) / sum(len(x) for x in votes.values()), 2)


def layout(n: int, pct: bool = False) -> tuple[list[float], float]:
    x, out = 0.0, []
    for i in range(n):
        out.append(x + ADV / 2)
        x += ADV
        if (n - i - 1) % 3 == 0 and i < n - 1:
            x += COMMA
    if pct:
        x += PCT
    return [(o - x / 2) * K for o in out], x * K


def _unit(a: np.ndarray) -> np.ndarray:
    z = a - a.mean((-2, -1), keepdims=True)
    return z / (np.linalg.norm(z, axis=(-2, -1), keepdims=True) + 0.5)


def read(cell: np.ndarray, weight: str = "regular", pct: bool = False, nmax: int = 6) -> tuple[int | None, float]:
    """(number, confidence 0..1) of an ink() cell; (None, best score) when no reading explains it."""
    t = shapes()[weight]
    tz = _unit(t).reshape(10, -1)
    h, w = cell.shape
    p = np.pad(cell, PAD)
    # every place a digit can be (7 heights x every column) against the ten shapes, once for the whole cell
    ys = [MID + dy - TH // 2 + PAD for dy in range(-3, 4)]
    win = np.lib.stride_tricks.sliding_window_view(p[ys[0]:ys[-1] + TH], (TH, TW)).reshape(-1, TH * TW)
    win = win - win.mean(1, keepdims=True)
    sc = ((win @ tz.T) / (np.sqrt(np.einsum("ij,ij->i", win, win))[:, None] + 0.5)).reshape(7, -1, 10)
    sc = np.pad(sc, ((0, 0), (1, 1), (0, 0)), constant_values=-1)
    sc = np.maximum(np.maximum(sc[:, :-2], sc[:, 1:-1]), sc[:, 2:])       # each digit may sit a pixel off
    best: tuple[float, float, str, float] = (0.0, 0.0, "", 0.0)
    for n in range(1, (3 if pct else nmax) + 1):
        off, tw = layout(n, pct)
        if tw > w - 2:
            break
        X = np.round(w / 2 + np.array(off)[None] + np.arange(-4, 5, 2)[:, None] - TW / 2).astype(int) + PAD
        q3 = sc[:, X]                                        # height x shift x digit x shape
        m = q3.max(3)
        v3 = m.mean(2)
        i, j = np.unravel_index(int(v3.argmax()), v3.shape)
        two = np.partition(q3[i, j], -2, axis=1)
        v, lo, lead = float(v3[i, j]), float(m[i, j].min()), float((two[:, -1] - two[:, -2]).min())
        idx, xs, y = q3[i, j].argmax(1), X[j].tolist(), ys[i]
        # draw the reading and compare it with the whole cell: a part of a longer number leaves digits unexplained
        r = np.zeros_like(p)
        for d, x in zip(idx, xs):
            r[y:y + TH, x:x + TW] = np.maximum(r[y:y + TH, x:x + TW], t[d])
        a, b = p[PAD:-PAD, PAD:-PAD], r[PAD:-PAD, PAD:-PAD]
        if pct:                       # the % sign isn't drawn: leave it out of the comparison
            cut = int(xs[-1] - PAD + TW + 2)
            a, b = a[:, :cut], b[:, :cut]
        whole = float((_unit(a) * _unit(b)).sum())
        q = 0.5 * v + 0.5 * whole
        if q > best[0]:
            best = (q, lo, "".join(map(str, idx)), lead)
    q, lo, s, lead = best
    if not s or lo < MIN_DIGIT or q < MIN_CELL or lead < MIN_LEAD or (len(s) > 1 and s[0] == "0"):
        return None, round(q, 2)
    return int(s), round(min(0.99, q + 0.1), 2)


def read_rgb(rgb: np.ndarray, w_units: float, weight: str = "regular", pct: bool = False, nmax: int = 6) -> tuple[int | None, float]:
    """read() of a cell's pixels, by whichever way of separating text from background explains it better. Two clear
    readings that disagree = None."""
    a, qa = read(ink(rgb, w_units), weight, pct, nmax)
    b, qb = read(ink_local(rgb, w_units), weight, pct, nmax)
    if a is not None and b is not None and a != b:
        if abs(qa - qb) < 0.08:
            return None, round(max(qa, qb) - 0.4, 2)
        return (a, qa) if qa > qb else (b, qb)
    if a is None:
        return b, qb
    return a, max(qa, qb) if a == b else qa


# ------------------------------------------------------------------ the match length, HH:MM:SS, top right

CK, CW, CH = 4, 30, 60          # clock cell: pixels per unit, digit window


def read_clock(rgb: np.ndarray, w_units: float, h_units: float) -> tuple[int | None, float]:
    """(seconds, confidence) of an 'HH:MM:SS' line somewhere in the box. Its digits aren't all one width, so the six
    digits are found left to right: each within a digit's reach of the last, wider across the two colons."""
    t = shapes()["clock"]
    a = resize(rgb, int(w_units * CK), int(h_units * CK))
    bg = np.median(a.reshape(-1, 3), 0)
    d = np.abs(a - bg).sum(2)
    c = np.clip(d / max(float(np.percentile(d, 97)), 40.0), 0, 1)
    H, W = c.shape
    tz = _unit(t).reshape(10, -1)
    p = np.pad(c, CH)
    best = None
    for y in range(H // 2 - 14, H // 2 + 15, 2):
        w = np.lib.stride_tricks.sliding_window_view(p[y + CH - CH // 2:y + CH + CH // 2], CW, axis=1).transpose(1, 0, 2)
        w = w[CH - CW // 2:CH - CW // 2 + W]
        z = w - w.mean((1, 2), keepdims=True)
        m = (z / (np.linalg.norm(z, axis=(1, 2), keepdims=True) + 1.5)).reshape(W, -1) @ tz.T
        v, which = m.max(1), m.argmax(1)
        run, back = v.copy(), []
        for k in range(5):
            lo, hi = (42, 60) if k in (1, 3) else (20, 35)
            nxt, gap = np.full(W, -9.0), np.zeros(W, int)
            for g in range(lo, min(hi, W - 1)):
                q = np.full(W, -9.0)
                q[g:] = run[:-g]
                up = q > nxt
                nxt[up], gap[up] = q[up], g
            back.append(gap)
            run = nxt + v
        x = int(run.argmax())
        sc, xs = float(run[x]) / 6, [x]
        for gap in reversed(back):
            x -= int(gap[x])
            xs.append(x)
        if best is None or sc > best[0]:
            best = (sc, float(v[xs].min()), [int(which[i]) for i in reversed(xs)])
    if best is None:
        return None, 0.0
    sc, lo, n = best
    h, mi, s = n[0] * 10 + n[1], n[2] * 10 + n[3], n[4] * 10 + n[5]
    if sc < 0.65 or lo < 0.5 or h > 2 or mi > 59 or s > 59 or h * 3600 + mi * 60 + s < 30:
        return None, round(max(0.0, sc), 2)
    return h * 3600 + mi * 60 + s, round(min(0.99, sc + 0.1), 2)


# ------------------------------------------------------------------ your ult charge, the big white number bottom right

ULT_BOX = (196, 124, 56, 60)    # units from the right and bottom edges: left, top, right, bottom
ULT_K = (1.2, 1.32)              # cell pixels per unit: brings the number to the clock digits' size. The game draws it a tenth taller on a
                                 # 16:9 screen than on 16:10; read at the wrong size every 8 is a 6 and 10 is 11


def read_percent(rgb: np.ndarray, w_units: float, h_units: float) -> tuple[int | None, float]:
    """(0..99, confidence) of the white number in the ult box, or (None, score): no number there (ult ready, dead,
    a menu) or not clear. Read at both sizes the number can have; the one that fits better counts."""
    return max((_percent(rgb, w_units, h_units, k) for k in ULT_K), key=lambda r: (r[0] is not None, r[1]))


def _percent(rgb: np.ndarray, w_units: float, h_units: float, k: float) -> tuple[int | None, float]:
    a = resize(rgb, int(w_units * k), int(h_units * k))
    c = np.clip((a.min(2) - 150) / 70, 0, 1)
    if c.mean() < 0.01:
        return None, 0.0
    t = _unit(shapes()["clock"]).reshape(10, -1)
    H, W = c.shape
    p = np.pad(c, CH)
    one = two = None
    for y in range(H // 2 - 12, H // 2 + 13, 2):
        w = np.lib.stride_tricks.sliding_window_view(p[y + CH - CH // 2:y + CH + CH // 2], CW, axis=1).transpose(1, 0, 2)
        w = w[CH - CW // 2:CH - CW // 2 + W]
        m = _unit(w).reshape(W, -1) @ t.T
        v, which = m.max(1), m.argmax(1)
        i = int(v.argmax())
        if one is None or v[i] > one[0]:
            one = (float(v[i]), int(which[i]), i)
        for g in range(31, 45):
            if g >= W:
                break
            lo = np.minimum(v[:-g], v[g:])
            j = int(lo.argmax())
            if two is None or lo[j] > two[0]:
                two = (float(lo[j]), int(which[j]) * 10 + int(which[j + g]))
    if two and two[0] >= 0.6 and two[1] >= 10:
        return two[1], round(two[0], 2)
    if one and one[0] >= 0.66:
        i, cols = one[2], c[H // 2 - 24:H // 2 + 24].sum(0)
        beside = max(cols[max(0, i - 50):max(0, i - 18)].sum(), cols[i + 18:i + 50].sum())
        if beside < 0.35 * cols[max(0, i - 15):i + 15].sum():       # white next to it: a second digit that didn't read
            return one[1], round(one[0], 2)
    return None, round(one[0] if one else 0.0, 2)
