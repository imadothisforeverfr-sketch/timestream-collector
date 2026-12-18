"""local_cv: reads the end-of-match scoreboard off your screen with Windows' own OCR.

Allowed input only (Timestream's contract): the pixels of the game window as drawn on your screen.
Never game files, memory, logs or process internals, never Overwolf, never scraping or unofficial APIs.
Only YOUR row leaves this adapter; other players' names and numbers are used to find the columns and dropped.

- A complete, agreed reading (two frames in a row) becomes an inbox file (kind screen-capture, method ocr,
  with source.confidence (0..1), source.confidenceDetail (frames, per field) and source.needs_review).
- A reading that is missing your hero, the result or your row becomes a draft in state\\drafts\\ in the
  imports\\ format: fill in what's missing, move it to imports\\ and run --once.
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
from ..local_cv.machine import Emission, Machine, score
from ..local_cv.parse import Reading, parse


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

    def read(self, frame) -> Reading:
        words = self.ocr.read(frame.bgra, frame.width, frame.height)
        return parse(words, frame.width, frame.height, my_name=self.c.get("my_name") or "",
                     strip_rgb=frame.strip_rgb(), default_hero=self.c.get("default_hero"))

    # ---- adapter interface
    def poll(self) -> Iterable[tuple[str, dict]]:
        frame = self._frame()
        r = self.read(frame) if frame is not None else Reading(note="game window not found")
        self.last = r
        if self.image:   # one saved screenshot: no second frame to agree with
            if not r.is_scoreboard:
                print(f"[local_cv] {r.note}", file=sys.stderr)
                return []
            conf, review = score(r, 1)
            em = Emission(r, not r.missing(), review, conf, 1)
        else:
            em = self.machine.feed(r, self.clock())
        if em is None:
            return []
        tag = "ocr-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        if not em.complete:
            p = self._draft(tag, em)
            print(f"[local_cv] read the scoreboard but {', '.join(r.missing())} is missing: draft saved as {p.name}", file=sys.stderr)
            return []
        doc = self.to_doc(em)
        self._docs[tag] = doc
        return [(tag, doc)]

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
    def to_doc(em: Emission, ended_at: datetime | None = None) -> dict:
        r = em.reading
        me = {k: v for k, v in r.stats.items()}
        me["role"] = r.role
        return contract.build(
            source_name="timestream-collector", source_version=__version__, source_kind="screen-capture",
            method="ocr", confidence=em.confidence, needs_review=em.needs_review,
            ended_at=ended_at or datetime.now().astimezone(), mode=r.mode_text or "Other", result=r.result,
            hero_ids=[r.hero_id], match={"map": r.map, "durationSec": r.duration_sec, "replayId": r.replay_id}, me=me)

    def _draft(self, tag: str, em: Emission) -> Path:
        r = em.reading
        d = self.state_dir / "drafts"
        d.mkdir(parents=True, exist_ok=True)
        draft = {"_missing": r.missing(), "_note": r.note or "fill in what's missing, then move this file to imports\\",
                 "endedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "mode": r.mode_text or "Other", "result": r.result, "heroId": r.hero_id,
                 "map": r.map, "durationSec": r.duration_sec, "replayId": r.replay_id, **r.stats}
        p = d / f"{tag}.json"
        p.write_text(json.dumps(draft, indent=2), encoding="utf-8")
        return p
