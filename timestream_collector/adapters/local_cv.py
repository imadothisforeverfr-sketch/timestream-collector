"""local_cv: reads the end-of-match scoreboard off your screen with Windows' own OCR.

Allowed input only (Timestream's contract): the pixels of the game window as drawn on your screen.
Never game files, memory, logs or process internals, never Overwolf, never scraping or unofficial APIs.
Only YOUR row leaves this adapter; other players' names and numbers are used to find the columns and dropped.

- A complete, agreed reading (two frames in a row) becomes an inbox file (kind screen-capture, method ocr,
  with source.confidence (0..1), source.confidenceDetail (frames, per field) and source.needs_review).
- A reading that is missing your hero, the result or your row becomes a draft in state\\drafts\\ in the
  imports\\ format: fill in what's missing, move it to imports\\ and run --once.
- 2.0.2, opt-in (collector.json "local_cv": {"live": {"enabled": true}}): during the match the same frames also
  feed local_cv\\live.py (kill-feed rows naming you -> kill / death events with hero IDs, ult ring -> ult
  events, minimap arrow -> pos with space "minimap", team fights -> fight events); a proficiency screen seen
  on the way is sent as proficiency[] with the next match.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .. import __version__, contract
from ..config import DEFAULTS, ROOT
from ..local_cv import live
from ..local_cv.machine import BANNER, LOCKED, STABLE, Emission, Machine, score
from ..local_cv.parse import Reading, Word, norm, parse

# words that send a poll from the cheap top-band OCR to a full-frame OCR (end banner, scoreboard header, proficiency)
TRIGGERS = tuple(norm(x) for x in ("MEDALS", "FINAL", "HITS", "VICTORY", "DEFEAT", "DRAW", "PROFICIENCY"))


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
        self._polls = 0
        self._hot = False
        self.timing: dict[str, float] = {}   # last poll's cost per step, in ms (--watch --timing prints it)

    def next_delay(self) -> float | None:
        """Seconds until the next poll when sooner than the normal interval: once the end banner or the scoreboard
        is up, the confirming frame is taken right away instead of a whole interval later."""
        if self.machine.state in (BANNER, STABLE, LOCKED):
            return float(self.c["fast_interval_sec"])
        return None

    def _ensure_tracker(self, frame) -> None:
        """Start live reading on the first frame, only with a calibration profile for this screen that passed
        --calibration-check (unless local_cv.live.require_check is false, which only tests use)."""
        if self.tracker is not None or self.live_off or self.image:
            return
        me = self.c.get("my_name") or ""
        if not self.live_cfg["require_check"]:
            self.tracker = live.LiveTracker(me, self.live_cfg, self._portraits())
            return
        from ..local_cv import calibration, capture
        key = self.live_cfg["profile"]
        if key in (None, "", "auto"):
            key, note = calibration.resolve_key(calibration.root(self.live_cfg), frame.width, frame.height, capture.window_scale())
            if note:
                print(f"[local_cv] {note}", file=sys.stderr)
        s, pm, why = calibration.live_settings(calibration.root(self.live_cfg), key)
        if s is None:
            self.live_off = why
            print(f"[local_cv] in-match events stay off: {why}", file=sys.stderr)
            return
        own = self._portraits()   # state\\portraits\\<heroId>.png add to the profile's templates
        for hid, variants in own.templates.items():
            pm.templates.setdefault(hid, []).extend(variants)
        self.tracker = live.LiveTracker(me, s, pm)
        self.live_profile = key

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
        rect = capture.find_window(self.c["window_title"])
        return capture.grab(rect) if rect else None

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
        if self.tracker is not None and frame is not None:
            self._live(frame, words, r, now)
        if self.image:   # one saved screenshot: no second frame to agree with
            if not r.is_scoreboard:
                print(f"[local_cv] {r.note}", file=sys.stderr)
                return []
            conf, review = score(r, 1)
            em = Emission(r, not r.missing(), review, conf, 1)
        else:
            em = self.machine.feed(r, now)
        if em is None:
            return []
        events, prof = None, None
        if self.tracker is not None:
            events = self.tracker.events(end=now, duration=r.duration_sec) or None
            prof = self.tracker.take_proficiency() or None
            self.tracker.reset()
        tag = "ocr-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        if not em.complete:
            p = self._draft(tag, em, events, prof)
            print(f"[local_cv] read the scoreboard but {', '.join(r.missing())} is missing: draft saved as {p.name}", file=sys.stderr)
            return []
        doc = self.to_doc(em, events=events, proficiency=prof)
        if events or prof:
            doc = self._keep_match_safe(em, doc)
        self._docs[tag] = doc
        return [(tag, doc)]

    def _keep_match_safe(self, em: Emission, doc: dict) -> dict:
        """The scoreboard is the source of truth: if the in-match extras would get the file refused, they are
        dropped and the match goes without them (source.liveDropped says why)."""
        lists = dict(modes=contract.CONFIRMED_MODES, kinds=contract.CONFIRMED_KINDS)
        try:
            contract.validate(doc, **lists)
            return doc
        except contract.ContractError as ex:
            base = self.to_doc(em)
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
               proficiency: list | None = None) -> dict:
        r = em.reading
        me = {k: v for k, v in r.stats.items()}
        me["role"] = r.role
        return contract.build(
            source_name="timestream-collector", source_version=__version__, source_kind="screen-capture",
            method="ocr", confidence=em.confidence, needs_review=em.needs_review,
            ended_at=ended_at or datetime.now().astimezone(), mode=r.mode_text or "Other", result=r.result,
            hero_ids=[r.hero_id], match={"map": r.map, "durationSec": r.duration_sec, "replayId": r.replay_id}, me=me,
            events=events, proficiency=proficiency)

    def _draft(self, tag: str, em: Emission, events: list | None = None, proficiency: list | None = None) -> Path:
        r = em.reading
        d = self.state_dir / "drafts"
        d.mkdir(parents=True, exist_ok=True)
        draft = {"_missing": r.missing(), "_note": r.note or "fill in what's missing, then move this file to imports\\",
                 "endedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "mode": r.mode_text or "Other", "result": r.result, "heroId": r.hero_id,
                 "map": r.map, "durationSec": r.duration_sec, "replayId": r.replay_id, **r.stats}
        if events:
            draft["events"] = events
        if proficiency:
            draft["proficiency"] = proficiency
        p = d / f"{tag}.json"
        p.write_text(json.dumps(draft, indent=2), encoding="utf-8")
        return p
