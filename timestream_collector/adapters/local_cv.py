"""local_cv: reads the end-of-match scoreboard off your screen with Windows' own OCR.

Allowed input only (Timestream's contract): the pixels of the game window as drawn on your screen.
Never game files, memory, logs or process internals, never Overwolf, never scraping or unofficial APIs.
Only YOUR row leaves this adapter; other players' names and numbers are used to find the columns and dropped.

- A complete, agreed reading (two frames in a row) becomes an inbox file (kind screen-capture, method ocr,
  with source.confidence (0..1), source.confidenceDetail (frames, per field) and source.needs_review).
- A reading that is missing your hero, the result or your row becomes a draft in state\\drafts\\ in the
  imports\\ format: fill in what's missing, move it to imports\\ and run --once.
- The current HUD is read by its layout (local_cv\\board.py): all 12 rows, map, match length and match ID. The other
  rows leave as hero IDs and numbers only (lobby[] and "timeline"), never a name.
- 2.0.2, opt-in (collector.json "local_cv": {"live": {"enabled": true}}): during the match the same frames also
  feed local_cv\\track.py (or live.py for older HUDs: kill-feed rows naming you -> kill / death events with hero IDs, ult ring -> ult
  events, minimap arrow -> pos with space "minimap", team fights -> fight events); a proficiency screen seen
  on the way is sent as proficiency[] with the next match.
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .. import __version__, contract
from ..config import DEFAULTS, ROOT
from ..local_cv import live
from ..local_cv.machine import BANNER, COOLDOWN, IDLE, LOCKED, STABLE, Emission, Machine, score
from ..local_cv.parse import Reading, Word, hero_by_id, is_18v18, norm, parse

# words that send a poll from the cheap top-band OCR to a full-frame OCR (end banner, scoreboard header, proficiency)
TRIGGERS = tuple(norm(x) for x in ("MEDALS", "FINAL", "HITS", "VICTORY", "DEFEAT", "DRAW", "PROFICIENCY"))
HOLD_SEC = 20.0           # how long a scoreboard may stay up unread (length, other rows) before it is sent as it is
BOARD_READS = 3           # full 12-row readings to vote over (a second or two each)
FADE_SEC = 1.5            # the scoreboard fades in: give the layout this long before settling for the words alone
SAID_SEC = 45.0           # VICTORY / DEFEAT seen this long before the scoreboard is its result
FEED_SEC = 0.6            # while kills are coming in, the kill feed corner is read this often between two full polls
FIGHT_SEC = 10.0          # a kill seen this recently = a fight is on
LEFT_SEC = 12.0           # the line-up gone this long without a scoreboard: you left, use what was seen
TAB_OLD_SEC = 180.0       # ... if you looked at Tab this shortly before the end
AFTER_SENT_SEC = 240.0    # a line-up this soon after a scoreboard belongs to the match just sent
BLINK_SEC = 8.0           # it shows for 3 s, a splash covers it for 5 s, then it's back: gone this long = closed
FINISH_SEC = (40.0, 75.0) # the scoreboard can close before the length (or even the result) was up: the next screens have this long to say it
TAB_EVERY = 3.0           # look for your hero's name on the Tab scoreboard this often


class EndScreen:
    """What the end scoreboard has shown so far, voted over its frames."""

    def __init__(self, t: float):
        self.first = self.seen = t
        self.boards: list = []
        self.own: list = []
        self.big = False               # the 18v18 table
        self.votes: dict[str, Counter] = {}

    def vote(self, key: str, value) -> None:
        if value:
            self.votes.setdefault(key, Counter())[value] += 1

    def best(self, key: str):
        c = self.votes.get(key)
        return c.most_common(1)[0][0] if c else None


class LineUp:
    """The end of a match as the big VICTORY / DEFEAT and the line-up screen show it."""

    def __init__(self, first: float, seen: float, result: str):
        self.first, self.seen, self.result = first, seen, result
        self.match_id: str | None = None         # as it was when the big word came up: the next match may load before this is sent
        self.card: tuple[float, str] | None = None
        self.n = 0
        self.votes: dict[str, Counter] = {}


class Pending:
    """A scoreboard that was read but doesn't say yet who won or how long it took. The game shows it for three seconds, then
    the MVP, and only then VICTORY / DEFEAT with the map and the length."""

    def __init__(self, em: Emission, end: EndScreen, now: float, match_id: str | None, card):
        self.em, self.end, self.at, self.match_id, self.card = em, end, now, match_id, card


def mvp_result(frame, words: list) -> str | None:
    """The scoreboard marks the best player of the winners MVP and of the losers SVP, left of their row; your team is on top."""
    s, votes = min(frame.width / 1920, frame.height / 1080), Counter()
    for w in (w if isinstance(w, Word) else Word.of(w) for w in words):
        if norm(w.text) in ("MVP", "SVP") and w.h >= 24 * s and w.cx < frame.width / 2 - 740 * s and abs(w.cy - frame.height / 2) < 300 * s:
            votes["win" if (norm(w.text) == "MVP") == (w.cy < frame.height / 2) else "loss"] += 1
    return votes.most_common(1)[0][0] if len(votes) == 1 else None


def gold_share(frame, line: list) -> float:
    """Share of gold pixels (the game's own-row highlight) in a scoreboard row's number boxes."""
    hit = tot = 0
    for w in line:
        if not any(ch.isdigit() for ch in w.text):
            continue
        for j in range(3):
            for i in range(6):
                x, y = int(w.x + w.w * (i + 0.5) / 6), int(w.y + w.h * (j + 0.5) / 3)
                if 0 <= x < frame.width and 0 <= y < frame.height:
                    k = (y * frame.width + x) * 4
                    b, g, r = frame.bgra[k], frame.bgra[k + 1], frame.bgra[k + 2]
                    tot += 1
                    hit += r > 170 and g > 100 and b < 120 and r - b > 80
    return hit / tot if tot else 0.0


def lilac_share(frame, line: list) -> float:
    """Share of the row's background in the game's own-row lilac (your row is lighter than the other purple rows:
    about (140, 110, 230) against (60, 40, 120)), sampled just above and below the text across the whole row."""
    if not line:
        return 0.0
    x0, x1 = min(w.x for w in line), max(w.x + w.w for w in line)
    y0, y1 = min(w.y for w in line), max(w.y + w.h for w in line)
    hit = tot = 0
    for y in (y0 - (y1 - y0) * 0.25, y1 + (y1 - y0) * 0.25):
        for i in range(40):
            x = int(x0 + (x1 - x0) * (i + 0.5) / 40)
            if 0 <= x < frame.width and 0 <= int(y) < frame.height:
                k = (int(y) * frame.width + x) * 4
                b, g, r = frame.bgra[k], frame.bgra[k + 1], frame.bgra[k + 2]
                tot += 1
                hit += b > 190 and b > r + 40 and b > g + 60
    return hit / tot if tot else 0.0


def own_row_score(frame, line: list) -> float:
    return max(gold_share(frame, line), lilac_share(frame, line))


class LocalCV:
    name = "local_cv"
    source_kind = "screen-capture"

    def __init__(self, cfg: dict | None = None, state_dir: Path | None = None,
                 frames: Iterator | None = None, ocr=None, clock: Callable[[], float] = time.time,
                 image: Path | None = None):
        self.c = {**DEFAULTS["local_cv"], **((cfg or {}).get("local_cv") or {})}
        self.machine = Machine(clear_frames=int(self.c["clear_frames"]), cooldown_sec=float(self.c["cooldown_sec"]))
        self.state_dir = Path(state_dir) if state_dir else ROOT / "state"
        self._frames, self._ocr, self.clock, self.image = frames, ocr, clock, image
        self._docs: dict[str, dict] = {}
        self.last: Reading | None = None
        self.live_cfg = {**live.DEFAULTS, **(self.c.get("live") or {})}
        self.tracker: live.LiveTracker | None = None
        self.live_off: str = "" if self.live_cfg["enabled"] else "local_cv.live.enabled is false"
        self._live_size: tuple[int, int] | None = None   # the window size the tracker's places are for
        self._no_size: tuple[int, int] | None = None     # a size without in-match reading, said once
        self._polls = 0
        self._tab: tuple[float, str, dict] | None = None       # the last Tab scoreboard: when, your hero, your line
        self._line: LineUp | None = None                       # the line-up after a match, while no scoreboard was seen
        self._sent_at = float("-inf")
        self._pend: Pending | None = None                      # a scoreboard waiting for its result or length
        self._card: tuple[float, str] | None = None      # when the loading screen was up, and the mode on it ("" = another mode)
        self._rect: tuple[int, int, int, int] | None = None     # the game's window at the last full poll
        self._full_at: float | None = None
        self._edge = True                       # ultrawide: the HUD sits at the edges of the window (else in the middle 16:9 part)
        self._edge_sure = False
        self._hot = False
        self._art = None
        self._said: tuple[float, str | None] = (float("-inf"), None)
        self._end: EndScreen | None = None
        self._ids: Counter = Counter()          # match IDs seen since the last match was sent
        self._next_id = self._next_tab = 0.0
        self.timing: dict[str, float] = {}   # last poll's cost per step, in ms (--watch --timing prints it)

    def next_delay(self) -> float | None:
        """Seconds until the next poll when sooner than the normal interval: once the end banner or the scoreboard
        is up, the confirming frame is taken right away instead of a whole interval later."""
        if self.machine.state in (BANNER, STABLE, LOCKED):
            return float(self.c["fast_interval_sec"])
        return FEED_SEC if self._fight(self.clock()) else None

    # ---- the kill feed between two polls: in a fight rows come and go faster than a poll, so while kills are coming in,
    # only that corner of the screen is read in between (a small grab and a small OCR, nothing else)
    def _fight(self, now: float) -> bool:
        kf = getattr(self.tracker, "kf", None)
        return bool(self._rect and kf is not None and kf.kills and now - kf.kills[-1].last < FIGHT_SEC
                    and self.machine.state not in (BANNER, STABLE, LOCKED))

    def _feed_only(self, now: float) -> None:
        import numpy as np
        from ..local_cv import capture
        left, top, w, h = self._rect
        if capture.is_wide(w, h):
            vw = int(round(h * 16 / 9))
            left, w = left + (w - vw if self._edge else (w - vw) // 2), vw
        s = min(w / 1920, h / 1080)
        bw, bh = min(w, int(560 * s)), min(h, int(230 * s))
        c = capture.grab((left + w - bw, top, bw, bh))
        k = 2 if h < self.live_cfg["feed_upscale_below"] else 1
        ws = self.ocr.read_box(c, (0, 0, bw, bh), k)
        px = np.zeros((h, w, 3), np.uint8)
        px[:bh, w - bw:] = np.frombuffer(c.bgra, np.uint8).reshape(c.height, c.width, 4)[..., :3]
        self.tracker.feed_only(now, px, [Word(q.text, q.x + w - bw, q.y, q.w, q.h) for q in ws])

    def _ensure_tracker(self, frame) -> None:
        """Start live reading on the first frame, only with a calibration profile for this screen that passed
        --calibration-check (unless local_cv.live.require_check is false, which only tests use)."""
        if self.live_off or self.image:
            return
        if self.tracker is not None:
            if self._live_size and self._live_size != (frame.width, frame.height) and self._layout(frame):
                self._resize_tracker(frame)
            return
        me = self.c.get("my_name") or ""
        if not self.live_cfg["require_check"]:
            self.tracker = self._tracker(me, self.live_cfg, self._portraits())
            return
        from ..local_cv import calibration, capture
        key, base, size = self.live_cfg["profile"], calibration.live_root(self.live_cfg), (frame.width, frame.height)
        if size == self._no_size:
            return
        auto = key in (None, "", "auto")
        if auto:
            key, note = calibration.resolve_key(base, *size, capture.window_scale())
            if note:
                print(f"[local_cv] {note}", file=sys.stderr)
        s, pm, why = calibration.live_settings(base, key)
        if s is None and auto and self._layout(frame):     # any other 16:9 or 16:10 size: the same HUD, bigger or smaller
            s, pm, frm = calibration.scaled_settings(base, *size)
            if s is not None:
                print(f"[local_cv] {size[0]}x{size[1]}: using the places measured on {frm}, scaled", file=sys.stderr)
        if s is None:
            self._no_size = size               # another window size later gets its own try
            print(f"[local_cv] in-match events stay off: {why}", file=sys.stderr)
            return
        own = self._portraits()   # state\\portraits\\<heroId>.png add to the profile's templates
        for hid, variants in own.templates.items():
            pm.templates.setdefault(hid, []).extend(variants)
        self.tracker = self._tracker(me, s, pm)
        self.live_profile, self._live_size = key, size

    def _resize_tracker(self, frame) -> None:
        """The game's window changed size mid-session: new places on the screen, everything seen so far is kept."""
        from ..local_cv import calibration, capture
        base, size = calibration.live_root(self.live_cfg), (frame.width, frame.height)
        key, _note = calibration.resolve_key(base, *size, capture.window_scale())
        s, _pm, _why = calibration.live_settings(base, key)
        if s is None:
            s, _pm, _frm = calibration.scaled_settings(base, *size)
        if s is not None:
            self.tracker.c.update({k: s[k] for k in ("killfeed_roi", "ult_box")})
        self._live_size = size

    def _tracker(self, me: str, cfg: dict, pm: live.PortraitMatcher):
        """The whole-match reader for the current HUD (ult % box); the older one for ring HUDs."""
        if not {**live.DEFAULTS, **cfg}["ult_box"]:
            return live.LiveTracker(me, cfg, pm)
        from ..local_cv.track import MatchTracker
        return MatchTracker(me, cfg, self.art)

    @property
    def art(self):
        """Your labelled hero pictures, calibration\\art\\ ; without any, the set that comes with the tool."""
        if self._art is None:
            from ..local_cv import calibration, heroart
            root = Path(self.live_cfg.get("calibration_dir") or calibration.root(self.live_cfg)) / "art"
            self._art = heroart.HeroArt.load(root, lambda n: (hero_by_id(n) or calibration._hero_exact(n) or {}).get("id"))
            self._art.add_from(self.state_dir / "learned_art", lambda n: n if hero_by_id(n) else None)
            if not self.live_cfg.get("calibration_dir") and not any((root / "strip").glob("*.png")):
                self._art.add_packed(calibration.DATA / "heroart.npz")
        return self._art

    def _portraits(self) -> live.PortraitMatcher:   # noqa: C901
        """Your own captures of the kill-feed portraits, state\\portraits\\<heroId>.png (none ship with this tool)."""
        lc = self.live_cfg
        pm = live.PortraitMatcher(size=lc["portrait_size"], other_floor=lc["portrait_other_floor"],
                                  min_conf=lc["portrait_min_conf"], min_margin=lc["portrait_min_margin"])
        d = self.state_dir / "portraits"
        if d.is_dir():
            from ..local_cv import capture
            for f in sorted(d.glob("*.png")):
                if contract.is_hero_id(f.stem):
                    try:
                        from ..local_cv import pngio
                        fr = pngio.read(f)
                        pm.add(f.stem, fr, (0, 0, fr.width, fr.height))
                    except (OSError, ImportError, RuntimeError) as ex:
                        print(f"[local_cv] portrait {f.name} skipped: {ex}", file=sys.stderr)
        return pm

    # ---- frames and OCR (both replaceable in tests)
    @property
    def ocr(self):
        if self._ocr is None:
            from ..local_cv.ocr import WinOcr
            self._ocr = WinOcr()
        return self._ocr

    def _frame(self):
        if self._frames is not None:
            return next(self._frames, None)
        from ..local_cv import capture
        if self.image:
            return capture.load_image(self.image)
        rect = self._rect = capture.find_window(self.c["window_title"])
        return self._wide(capture.grab(rect)) if rect else None

    def _wide(self, frame):
        """21:9 and 32:9: seen as 16:9 from here on. Whether the HUD is at the edges or in the middle shows once your hero's
        picture is found in one of the two places."""
        from ..local_cv import board as bd, capture
        if not capture.is_wide(frame.width, frame.height):
            return frame
        out = capture.widescreen(frame, self._edge)
        if not self._edge_sure:
            if bd.read_hud(bd.pixels(out), self.art)[0]:
                self._edge_sure = True
            else:
                other = capture.widescreen(frame, not self._edge)
                if bd.read_hud(bd.pixels(other), self.art)[0]:
                    self._edge, self._edge_sure, out = not self._edge, True, other
        return out

    def _info(self, frame) -> dict:
        """Map, map type and length from the top right (on ultrawide: wherever this screen keeps them)."""
        from ..local_cv import board as bd, capture
        info = bd.read_info(frame, self.ocr)
        raw = getattr(frame, "raw", None)
        if raw is not None and not info.get("durationSec"):
            info = {**info, **bd.read_info(capture.widescreen(raw, not self._edge), self.ocr)}
        return info

    def _layout(self, frame) -> bool:
        """Big enough, and a shape the layout was measured for."""
        return frame.height >= 700 and 1.55 <= frame.width / frame.height <= 1.85

    def _end_screen(self, frame, words: list, r: Reading, now: float) -> Reading:
        """Read the end scoreboard by its layout and add it to the word reading. Each frame votes; the reading is held
        back (r.hold) until the match length and the other rows are in, or HOLD_SEC is over."""
        flat = "".join(norm(w.text if isinstance(w, Word) else w.get("t", "")) for w in words)
        for word, res in (("VICTORY", "win"), ("DEFEAT", "loss")):
            if word in flat:
                self._said = (now, res)         # the big word comes a few seconds before the scoreboard
                if not r.is_scoreboard:
                    self._note_line_up(frame, res, now)
        if self._end is not None and now - self._end.seen > BLINK_SEC and not r.is_scoreboard:
            self._end = None if now - self._end.first > 60 or not self._end.own else self._end
            return r
        up = self._end is not None and now - self._end.seen <= BLINK_SEC
        if self.machine.state == COOLDOWN or not self._layout(frame) or not (up or r.is_scoreboard or r.banner and any(
                norm(w.text if isinstance(w, Word) else w.get("t", "")).startswith(("FINAL", "MEDAL", "ACCURA")) for w in words)):
            return r
        from ..local_cv import board as bd
        t = time.perf_counter()
        said = self._said[1] if now - self._said[0] <= SAID_SEC else None
        big = self._end is not None and self._end.big or is_18v18(" ".join(w.text if isinstance(w, Word) else w.get("t", "") for w in words))
        whole = getattr(frame, "raw", frame)      # the scoreboard is in the middle, sized by the window's height or its width
        i, row = bd.read_own18(whole, self.art) if big else bd.read_own(whole, self.art)
        ok = row is not None and {"kills", "deaths"} <= set(row.stats) and len(row.stats) >= 5
        if not ok and not r.is_scoreboard:
            r.skip = up and self.machine.state in (STABLE, LOCKED)     # covered for a moment: neither gone nor read
            return r
        if self._end is None:
            self._end = EndScreen(now)
        e = self._end
        e.big = big
        if ok or r.is_scoreboard:
            e.seen = now
        r.result = r.result if r.confidence.get("result", 0) >= 0.9 else said or r.result
        if said:
            r.confidence["result"] = 0.95
        if not ok:
            wait = HOLD_SEC if r.missing() else FADE_SEC       # the word reader may have your line all the same
            r.hold = not self.image and now - e.first < wait
            r.skip = up and bool(e.own)          # one unreadable frame: wait for the next instead of starting over
            return r
        if not r.is_scoreboard:                 # OCR lost one of the two header words: the layout says it all the same
            r = parse([*words, *(Word(x, 0, 0, 1, 1) for x in ("MEDALS", "FINAL HITS"))], frame.width, frame.height,
                      strip_rgb=frame.strip_rgb())
            if said:
                r.result, r.confidence["result"] = said, 0.95
        e.own.append((i, row))
        same = [q for j, q in e.own if j == i]
        if not big and len(e.boards) < BOARD_READS and (len(e.own) >= 2 or self.image):
            b = bd.read_board(whole, self.art)
            if b is not None:
                e.boards.append(b)
        info = self._info(frame)
        for k in ("map", "mapType", "durationSec"):
            e.vote(k, info.get(k))
        flat = {norm(w.text if isinstance(w, Word) else w.get("t", "")) for w in words}
        e.vote("mode", "Competitive" if flat & {"BAN", "BANS"} else None)
        e.vote("result", r.result if r.confidence.get("result", 0) >= 0.9 else mvp_result(frame, words))
        # your line: every frame of it and of the full boards has a vote
        own = bd.merge([bd.Board([q if n == i else bd.Row(0 if n < 6 else 1) for n in range(12)], i) for q in same[-5:]] + [b for b in e.boards if b.own == i])
        me = own.rows[i]
        r.stats = dict(me.stats)
        for f in list(r.confidence):
            if f in bd.COLS or f == "row":
                r.confidence.pop(f)
        r.confidence.update({f: round(me.conf[f], 2) for f in me.stats}, row=0.95)
        hid = me.hero_id
        if hid:
            r.hero_id, r.confidence["hero"] = hid, round(min(0.95, me.hero_conf + 0.2), 2)
        elif getattr(self.tracker, "heroes", None):
            r.hero_id, r.confidence["hero"] = self.tracker.heroes[-1][1], 0.85     # the Tab scoreboard wrote it out
        if r.hero_id:
            h = hero_by_id(r.hero_id) or {}
            r.hero_name, r.role = h.get("name"), h.get("role")
        if e.best("result"):
            r.result, r.confidence["result"] = e.best("result"), max(0.9, r.confidence.get("result", 0))
        r.map, r.map_type, r.duration_sec = e.best("map") or r.map, e.best("mapType"), e.best("durationSec") or r.duration_sec
        r.mode_text = "18v18" if big else r.mode_text or e.best("mode")
        r.note = ""
        for k, v in (("map", r.map), ("durationSec", r.duration_sec), ("mode", r.mode_text)):
            if v:
                r.confidence.setdefault(k, 0.9)
        r.votes = len(same)
        want = 2 if not big and (e.boards or len(e.own) < 4) else 0           # 18v18: only your own row is read
        r.hold = not self.image and now - e.first < HOLD_SEC and (not r.duration_sec or not r.hero_id or not r.result
                                                                     or not {"kills", "deaths", "assists"} <= set(r.stats) or len(e.boards) < want)
        spent = time.perf_counter() - t
        self.timing["board"] = spent * 1000
        e.seen = now + spent                     # reading 12 rows takes a moment: that isn't the scoreboard being gone
        return r

    def _side_reads(self, frame, now: float, playing: bool) -> None:
        """Small text now and then: the match ID in the corner, and your hero's name while Tab is held."""
        if self.image or not self._layout(frame) or self._frames is not None and not self.c.get("side_reads"):
            return
        from ..local_cv import board as bd
        if now >= self._next_id and sum(self._ids.values()) < 40:
            self._next_id = now + (5.0 if max(self._ids.values(), default=0) < 3 else 30.0)
            mid = bd.read_match_id(frame, self.ocr, now)
            if mid:
                self._ids[mid] += 1
        if playing:
            mode = bd.read_card_mode(frame, self.ocr)
            if mode is not None:
                self._card = (now, mode)
        if playing and hasattr(self.tracker, "note_hero") and now >= self._next_tab:
            hid = bd.read_tab_hero(frame, self.ocr)
            self._next_tab = now + (TAB_EVERY if hid else 0.0)
            self.tracker.note_hero(now, hid)
            hud = getattr(self.tracker, "hud", None)
            if hid:
                self.tracker.wrote(now, hid, True)
            elif not hud or hud[-1][1] != 1:             # no HUD: the hero pick screen may be up
                self.tracker.wrote(now, bd.read_pick(frame, self.ocr), False)
            if hid:
                b = bd.read_tab(frame, self.ocr)
                if b is not None and b.me is not None and {"kills", "deaths", "assists"} <= set(b.me.stats):
                    self._tab = (now, hid, dict(b.me.stats))

    # ---- the scoreboard closed before everything was up
    def _finish(self, frame, em: Emission | None, now: float) -> bool:
        """Adds what this screen says to the waiting match; True once it is whole, or nothing more will come."""
        p = self._pend
        r, e = p.em.reading, p.end
        if em is not None:                        # opened once more: that one has it all
            for f in ("result", "map", "map_type", "duration_sec"):
                setattr(r, f, getattr(r, f) or getattr(em.reading, f))
        over = frame is None or em is not None or now - p.at > FINISH_SEC[not r.result]
        if frame is not None and self._layout(frame):
            from ..local_cv import board as bd
            over = over or bd.read_hud(bd.pixels(frame), self.art)[0] == 1          # you're playing again
            if not over:
                info = self._info(frame)
                for k in ("map", "mapType", "durationSec"):
                    e.vote(k, info.get(k))
        if self._said[0] >= e.first - SAID_SEC:
            r.result = r.result or self._said[1]
        r.map, r.map_type, r.duration_sec = r.map or e.best("map"), r.map_type or e.best("mapType"), r.duration_sec or e.best("durationSec")
        for k, v in (("result", r.result), ("map", r.map), ("durationSec", r.duration_sec)):
            if v:
                r.confidence[k] = max(0.9, r.confidence.get(k, 0))
        return bool(over or r.result and r.duration_sec)

    # ---- you left before the scoreboard came up: the line-up says result, map and length, your last look at Tab the numbers
    def _note_line_up(self, frame, result: str, now: float) -> None:
        if self.image or now - self._sent_at < AFTER_SENT_SEC or not self._layout(frame):
            return
        if self._line is None or now - self._line.seen > 60:
            self._line = LineUp(now, now, result)
            self._line.match_id, self._line.card = self._match_id(), self._card
        e = self._line
        e.seen, e.result = now, result
        if e.n < 6:
            from ..local_cv import board as bd
            info = self._info(frame)
            if info.get("durationSec") and info.get("map"):
                e.n += 1
                for k in ("map", "mapType", "durationSec"):
                    e.votes.setdefault(k, Counter())[info.get(k)] += 1

    def _no_board(self, now: float) -> tuple[Emission, float] | None:
        e = self._line
        if e is None:
            return None
        if self._end is not None or self.machine.state != IDLE:      # its scoreboard is up after all
            return None
        if now - e.seen < (LEFT_SEC if e.n else 90.0):               # no length yet: the big word, then a replay, then the line-up
            return None
        self._line = None
        best = {k: c.most_common(1)[0][0] for k, c in e.votes.items()}
        long, tab = best.get("durationSec"), self._tab
        if tab is not None and not 0 <= e.first - tab[0] <= min(TAB_OLD_SEC, long or TAB_OLD_SEC):
            tab = None
        hid = tab[1] if tab and long else self._played_to(e.first)
        if self.tracker is None or hid is None:
            print("[local_cv] a match ended without its scoreboard and it isn't clear that you played it: not saved", file=sys.stderr)
            return None
        h = hero_by_id(hid) or {}
        r = Reading(is_scoreboard=True, note="", result=e.result, hero_id=hid, hero_name=h.get("name"), role=h.get("role"), map=best.get("map"),
                    map_type=best.get("mapType"), duration_sec=long, match_id=e.match_id, stats=dict(tab[2]) if tab else {})
        r.confidence.update({"result": 0.95, "hero": 0.9, "row": 0.5, **{f: 0.5 for f in r.stats}})
        conf, _review = score(r, 1)
        return Emission(r, bool(r.result and hid), True, conf, 1), e.first

    def _played_to(self, end: float) -> str | None:
        """Your hero when the match that ended at `end` was watched for minutes with your own HUD up to the end: then it was
        played, and not a replay or somebody's profile."""
        t = self.tracker
        if t is None or not hasattr(t, "last_played"):
            return None
        last = t.last_played()
        sec, _blank = t.played(lambda q: q <= end)
        return t.hero_at(end) if last is not None and end - last <= 90 and sum(sec.values()) >= 120 else None

    @staticmethod
    def _top_up(stats: dict, events: list | None, since: float) -> None:
        """Your kills and deaths seen after that look at Tab go on top (assists can't be seen)."""
        for e in events or []:
            f = {"kill": "kills", "death": "deaths"}.get(e.get("type"))
            if f and f in stats and e.get("at", 0) > since + 1:
                stats[f] += 1

    @staticmethod
    def _card_mode(card: tuple[float, str] | None, end: float, duration: float | None) -> str | None:
        """The mode from the loading screen of the match that ended at `end` (the card comes up to a few minutes
        before the match clock starts: hero pick, bans). "" = another mode than the two."""
        if card is None or not duration:
            return None
        return card[1] if -30 <= end - duration - card[0] <= 420 else None

    def _match_id(self) -> str | None:
        """The newest match ID that was read the same way at least twice."""
        good = [m for m, n in self._ids.items() if n >= 2]
        return max(good, key=lambda m: int(m.split("_")[1])) if good else None

    def read(self, frame, words: list | None = None) -> Reading:
        if words is None:
            words = self.ocr.read(frame.bgra, frame.width, frame.height)
        return parse(words, frame.width, frame.height, my_name=self.c.get("my_name") or "",
                     strip_rgb=frame.strip_rgb(), default_hero=self.c.get("default_hero"),
                     row_hilite=lambda line: own_row_score(frame, line))

    def _ocr_words(self, frame) -> tuple[list, bool]:
        """(words, full). Mid-match most polls only need the top band (kill feed, end banner, scoreboard header,
        proficiency tab): about a third of the pixels. Any trigger word there, the end-of-match states, or every
        full_ocr_every-th poll, reads the whole frame."""
        ocr = self.ocr
        band = self.c.get("triage_band")
        self._polls += 1
        every = int(self.c.get("full_ocr_every") or 0)
        hit = lambda ws: any(trig in norm(w.text if isinstance(w, Word) else w.get("t", "")) for w in ws for trig in TRIGGERS)
        if (self.image or not band or not hasattr(ocr, "read_box") or self.machine.state in (BANNER, STABLE, LOCKED)
                or self._hot or (every and self._polls % every == 0)):
            t = time.perf_counter()
            words = ocr.read(frame.bgra, frame.width, frame.height)
            self.timing["ocr_full"] = (time.perf_counter() - t) * 1000
            self._hot = hit(words)          # a scoreboard still up: the next poll goes straight to full OCR
            return words, True
        t = time.perf_counter()
        words = ocr.read_box(frame, live.roi_box(band, frame.width, frame.height))
        self.timing["ocr_band"] = (time.perf_counter() - t) * 1000
        if hit(words):
            t = time.perf_counter()
            words = ocr.read(frame.bgra, frame.width, frame.height)
            self.timing["ocr_full"] = (time.perf_counter() - t) * 1000
            self._hot = True
            return words, True
        return words, False

    def _live(self, frame, words: list, r: Reading, now: float) -> None:
        """Hand the in-match parts of this frame to the tracker (nothing while the scoreboard is up)."""
        ws = [w if isinstance(w, Word) else Word.of(w) for w in words]
        if self.tracker.add_proficiency(ws, self.tracker.c.get("level_xp")):
            return
        if r.is_scoreboard or r.banner:
            return
        c = self.tracker.c
        box = live.roi_box(c["killfeed_roi"], frame.width, frame.height)
        x0, y0, x1, y1 = box
        small = frame.height < c["feed_upscale_below"]
        if hasattr(self.ocr, "read_box") and (small or not self._band_covers(box, frame)):
            t = time.perf_counter()
            feed = self.ocr.read_box(frame, box, 2 if small else 1)   # small text OCRs better enlarged
            self.timing["ocr_feed"] = (time.perf_counter() - t) * 1000
        else:
            feed = [w for w in ws if x0 <= w.cx <= x1 and y0 <= w.cy <= y1]
        t = time.perf_counter()
        self.tracker.feed(now, frame, feed)
        self.timing["live"] = (time.perf_counter() - t) * 1000

    def _band_covers(self, box, frame) -> bool:
        band = self.c.get("triage_band")
        if not band:
            return True
        b = live.roi_box(band, frame.width, frame.height)
        return b[0] <= box[0] and b[1] <= box[1] and box[2] <= b[2] and box[3] <= b[3]

    # ---- adapter interface
    def poll(self) -> Iterable[tuple[str, dict]]:
        self.timing = {}
        t = time.perf_counter()
        if self._rect is not None:
            start = self.clock()
            if self._full_at is not None and 0 <= start - self._full_at < float(self.c["interval_sec"]) - 0.1 and self._fight(start):
                self._feed_only(start)
                self.timing["feed_only"] = (time.perf_counter() - t) * 1000
                return []
            self._full_at = start
        frame = self._frame()
        self.timing["grab"] = (time.perf_counter() - t) * 1000
        words, full = self._ocr_words(frame) if frame is not None else ([], True)
        if full and frame is not None and "ocr_full" not in self.timing:
            self.timing["ocr_full"] = (time.perf_counter() - t) * 1000 - self.timing["grab"]
        r = self.read(frame, words) if frame is not None else Reading(note="game window not found")
        self.last = r
        now = self.clock()
        if frame is not None:
            self._ensure_tracker(frame)
            r = self.last = self._end_screen(frame, words, r, now)
            self._side_reads(frame, now, not (r.is_scoreboard or r.banner))
        if self.tracker is not None and frame is not None and self._pend is None:
            self._live(frame, words, r, now)
        if self.image:   # one saved screenshot: no second frame to agree with
            if not r.is_scoreboard:
                print(f"[local_cv] {r.note}", file=sys.stderr)
                return []
            conf, review = score(r, 1)
            em = Emission(r, not r.missing(), review, conf, 1)
        else:
            em = None if r.skip else self.machine.feed(r, now)
        left = None
        if em is None and self._line is not None:
            got = self._no_board(now)
            if got:
                em, left = got
        card = self._card
        if self._pend is not None:
            if not self._finish(frame, em, now):
                return []
            p, self._pend = self._pend, None
            conf, review = score(p.em.reading, p.em.frames)
            em, end, card, left = Emission(p.em.reading, not p.em.reading.missing(), review, conf, p.em.frames), p.end, p.card, None
            em.reading.match_id = em.reading.match_id or p.match_id
        elif em is None:
            return []
        else:
            end = self._end
            if left is None and end is not None and not self.image and (not em.reading.result or not em.reading.duration_sec):
                self._pend = Pending(em, end, now, self._match_id(), card)
                self._end, self._line, self._sent_at = None, None, now
                return []
        self._line, self._sent_at, self._end = None, now, None
        r = em.reading
        r.match_id = r.match_id or self._match_id()
        self._ids.clear()
        extra: dict = {}
        when = left if left is not None else end.first if end else now
        if end or left is not None:
            extra["ended_at"] = datetime.now().astimezone() - timedelta(seconds=max(0.0, now - when))
        from ..local_cv.board import from_match_id, length_from_id, lobby, role_of
        id_map, id_mode = from_match_id(r.match_id)
        if not r.duration_sec:                   # closed before the length was up
            r.duration_sec = length_from_id(r.match_id, when, len(getattr(self.tracker, "rounds", ())))
            if r.duration_sec:
                r.confidence["durationSec"] = 0.5
                em.confidence, em.needs_review = score(r, em.frames)[0], True
        old = self._old_screen(r, when)
        if not r.mode_text:                      # the loading screen says it, and so does the number of the map in the match ID
            m = None if old else self._card_mode(card, when, r.duration_sec)
            r.mode_text = id_mode if m is None else m
        r.map = id_map or r.map
        brd = self._board(end)
        if brd is not None:
            if brd.own is not None and end.own:        # your line had more frames to vote: a number they left open stays open
                brd.rows[brd.own].stats = {f: v for f, v in r.stats.items()}
            self._keep_unknown_art([x.strip for x in brd.rows if x.strip is not None and not x.hero_id and not x.me and not x.twin], strips=True)
        if self.tracker is not None:
            if old:
                print(f"[local_cv] in-match events left out: {old}", file=sys.stderr)
            elif hasattr(self.tracker, "finish"):
                out = self.tracker.finish(when, r.duration_sec, brd, r.hero_id, r.result, r.map_type)
                if end and end.big:
                    out["timeline"] = None     # the match page is made for 6v6
                extra.update(events=out["events"] or None, timeline=out["timeline"], heroes=out["heroes"], seconds=out.get("seconds"))
                self._keep_unknown_art(self.tracker.unknown_art())
                try:
                    self._learn_art(getattr(self.tracker, "learned", []))
                except OSError as ex:            # a picture that can't be kept never costs the match
                    print(f"[local_cv] new hero picture not kept: {ex}", file=sys.stderr)
            else:
                extra["events"] = self.tracker.events(end=when, duration=r.duration_sec) or None
            if left is not None and self._tab is not None and r.duration_sec:
                self._top_up(r.stats, extra.get("events"), self._tab[0] - (when - r.duration_sec))
            extra["proficiency"] = self.tracker.take_proficiency() or None
            self.tracker.reset()
        if brd is not None:
            extra["lobby"] = lobby(brd, extra.get("heroes") or ([r.hero_id] if r.hero_id else []))
        if extra.get("heroes"):                  # the scoreboard shows the hero you ended on, the match counts for the one you played most
            r.hero_id = extra["heroes"][0]
            r.role = role_of(r.hero_id) or r.role
        self._tab = None
        tag = "ocr-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        if not em.complete:
            p = self._draft(tag, em, extra.get("events"), extra.get("proficiency"))
            print(f"[local_cv] read the scoreboard but {', '.join(r.missing())} is missing: draft saved as {p.name}", file=sys.stderr)
            return []
        doc = self.to_doc(em, **extra)
        if set(extra) - {"ended_at"}:
            doc = self._keep_match_safe(em, doc, extra.get("ended_at"))
        self._docs[tag] = doc
        return [(tag, doc)]

    @staticmethod
    def _board(end: EndScreen | None):
        if end is None or not end.boards:
            return None
        from ..local_cv.board import merge
        return merge(end.boards)

    @staticmethod
    def _old_screen(r: Reading, end: float) -> str:
        """A scoreboard opened later from the match history isn't the end of a match that was just watched: the match ID
        says when the game made the match, and it can't have started long after that."""
        if not r.match_id or not r.duration_sec:
            return ""
        late = end - r.duration_sec - int(r.match_id.split("_")[1])
        return "" if -60 <= late <= 1200 else "this scoreboard is from an earlier match"

    def _learn_art(self, learned: list) -> None:
        """New looks of a hero, named by the match itself: used from now on and kept in state\\learned_art (heroes only)."""
        from ..local_cv import board as bd, pngio
        for kind, hid, a in learned[:12]:
            to = "strip" if kind == "strip" else "feed"
            d = self.state_dir / "learned_art" / to
            old = len(list(d.glob(f"{hid}.*.png"))) if d.is_dir() else 0
            if old >= 12:
                continue
            d.mkdir(parents=True, exist_ok=True)
            pic = bd.to_frame(a[7:31, 18:60] if kind == "feed" else a)
            pngio.write(d / f"{hid}.{datetime.now():%Y%m%d%H%M%S}-{old}.png", pic, (0, 0, pic.width, pic.height))
            self.art.add(to, hid, bd.pixels(pic))

    def _keep_unknown_art(self, crops: list, strips: bool = False) -> None:
        """Portraits no labelled picture matched, for you to name once (README "Hero pictures"). Pictures of heroes only."""
        d = self.state_dir / ("unknown_strips" if strips else "unknown_art")
        if not crops or (d.is_dir() and len(list(d.glob("*.png"))) > 200):
            return
        from ..local_cv import board as bd, pngio
        d.mkdir(parents=True, exist_ok=True)
        tag = datetime.now().strftime("%Y%m%d-%H%M%S")
        for i, a in enumerate(crops):
            pic = bd.to_frame(a if strips else a[7:31, 18:60])
            pngio.write(d / f"{tag}-{i}.png", pic, (0, 0, pic.width, pic.height))

    def _keep_match_safe(self, em: Emission, doc: dict, ended_at: datetime | None = None) -> dict:
        """The scoreboard is the source of truth: if the in-match extras would get the file refused, they are
        dropped and the match goes without them (source.liveDropped says why)."""
        lists = dict(modes=contract.CONFIRMED_MODES, kinds=contract.CONFIRMED_KINDS)
        try:
            contract.validate(doc, **lists)
            return doc
        except contract.ContractError as ex:
            base = self.to_doc(em, ended_at=ended_at)
            try:
                contract.validate(base, **lists)
            except contract.ContractError:
                return doc   # the match itself is bad: the usual rejected path says why
            base["source"]["liveDropped"] = str(ex)[:160]
            print(f"[local_cv] in-match events dropped, match sent without them: {ex}", file=sys.stderr)
            return base

    def committed(self, tag: str) -> None:
        self._docs.pop(tag, None)

    def failed(self, tag: str, why: str) -> None:
        doc = self._docs.pop(tag, None)
        d = self.state_dir / "rejected"
        d.mkdir(parents=True, exist_ok=True)
        if doc is not None:
            (d / f"{tag}.json").write_text(contract.dumps(doc), encoding="utf-8")
        (d / f"{tag}.json.why.txt").write_text(why + "\n", encoding="utf-8")

    def skipped(self, tag: str, why: str) -> None:
        self._docs.pop(tag, None)
        print(f"[local_cv] {tag}: {why}", file=sys.stderr)

    # ---- documents
    @staticmethod
    def to_doc(em: Emission, ended_at: datetime | None = None, events: list | None = None,
               proficiency: list | None = None, lobby: list | None = None, timeline: dict | None = None,
               heroes: list | None = None, seconds: dict | None = None) -> dict:
        r = em.reading
        me = {k: v for k, v in r.stats.items()}
        me["role"] = r.role
        if seconds:
            me["heroSeconds"] = dict(seconds)
        return contract.build(
            source_name="timestream-collector", source_version=__version__, source_kind="screen-capture",
            method="ocr", confidence=em.confidence, needs_review=em.needs_review,
            ended_at=ended_at or datetime.now().astimezone(), mode=r.mode_text or "Other", result=r.result,
            hero_ids=list(dict.fromkeys([*(heroes or []), r.hero_id])),
            match={"map": r.map, "durationSec": r.duration_sec, "replayId": r.replay_id, "matchId": r.match_id}, me=me,
            events=events, proficiency=proficiency, lobby=lobby, timeline=timeline)

    def _draft(self, tag: str, em: Emission, events: list | None = None, proficiency: list | None = None) -> Path:
        r = em.reading
        d = self.state_dir / "drafts"
        d.mkdir(parents=True, exist_ok=True)
        draft = {"_missing": r.missing(), "_note": r.note or "fill in what's missing, then move this file to imports\\",
                 "endedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "mode": r.mode_text or "Other", "result": r.result, "heroId": r.hero_id,
                 "map": r.map, "durationSec": r.duration_sec, "replayId": r.replay_id, "matchId": r.match_id, **r.stats}
        if events:
            draft["events"] = events
        if proficiency:
            draft["proficiency"] = proficiency
        p = d / f"{tag}.json"
        p.write_text(json.dumps(draft, indent=2), encoding="utf-8")
        return p
