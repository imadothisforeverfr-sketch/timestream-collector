"""local_cv state machine. Pure: feed it one Reading per captured frame and it says when to emit.

IDLE -> MATCH_END_BANNER -> SCOREBOARD_STABLE -> CONSENSUS_LOCKED -> EMIT_READY -> COOLDOWN -> IDLE

- MATCH_END_BANNER: VICTORY / DEFEAT or one of the scoreboard words is on screen, but not the whole scoreboard yet.
- SCOREBOARD_STABLE: MEDALS and FINAL HITS are both on screen; waiting for a second frame.
- CONSENSUS_LOCKED: two frames in a row gave the same result, hero and stat line (dual-frame consensus). A reading
  marked `hold` (the match length or the other rows aren't read yet) stays here until it isn't, or the scoreboard closes.
- EMIT_READY: the locked reading is handed out once, as a match (complete) or a draft (hero, result or your row missing).
- COOLDOWN: nothing more is emitted until the scoreboard has been gone for `clear_frames` frames and
  `cooldown_sec` has passed, so one scoreboard never makes two files.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .parse import Reading

IDLE, BANNER, STABLE, LOCKED, READY, COOLDOWN = (
    "IDLE", "MATCH_END_BANNER", "SCOREBOARD_STABLE", "CONSENSUS_LOCKED", "EMIT_READY", "COOLDOWN")
KEY_FIELDS = ("result", "hero", "kills", "deaths", "assists")
REVIEW_BELOW = 0.6


@dataclass
class Emission:
    reading: Reading
    complete: bool                 # False: a draft for you to finish (hero, result or your row missing)
    needs_review: bool
    confidence: dict
    frames: int


def _key(r: Reading) -> tuple:
    return (r.result, r.hero_id, r.mode_text, r.map, tuple(sorted(r.stats.items())))


def score(r: Reading, frames: int) -> tuple[dict, bool]:
    """Per-field confidence (two agreeing frames add a little), overall = the weakest key field."""
    bonus = 0.05 if frames >= 2 else 0.0
    fields = {k: round(min(0.99, v + bonus), 2) for k, v in r.confidence.items()}
    key = [fields.get(k, 0.0) for k in KEY_FIELDS]
    overall = round(min(key), 2) if key else 0.0
    low = [k for k, v in fields.items() if v < REVIEW_BELOW]
    return {"overall": overall, "frames": frames, "fields": fields}, bool(low) or overall < REVIEW_BELOW


@dataclass
class Machine:
    clear_frames: int = 3
    cooldown_sec: float = 20.0
    state: str = IDLE
    history: list[str] = field(default_factory=list)
    _prev: Reading | None = None
    _frames: int = 0
    _gone: int = 0
    _since: float = 0.0

    def _go(self, s: str) -> None:
        if s != self.state:
            self.state = s
            self.history.append(s)

    def feed(self, r: Reading, now: float) -> Emission | None:
        if self.state == COOLDOWN:
            self._gone = 0 if (r.is_scoreboard or r.banner) else self._gone + 1
            if self._gone >= self.clear_frames and now - self._since >= self.cooldown_sec:
                self._go(IDLE)
                self._prev = None
            return None

        if not r.is_scoreboard:
            if self._prev is not None and self._prev.hold and max(self._frames, self._prev.votes) >= 2:   # closed while still reading: use what's there
                return self._emit(self._prev, now)
            self._prev, self._frames = None, 0
            self._go(BANNER if r.banner else IDLE)
            return None

        if self.state in (IDLE, BANNER) or self._prev is None:
            self._go(STABLE)
            self._prev, self._frames = r, 1
            return None

        if _key(r) != _key(self._prev):      # the two frames disagree: start the count again
            self._prev, self._frames = r, 1
            return None

        self._frames += 1
        self._prev = r
        self._go(LOCKED)
        return None if r.hold else self._emit(r, now)

    def _emit(self, r: Reading, now: float) -> Emission:
        conf, review = score(r, self._frames)
        em = Emission(reading=r, complete=not r.missing(), needs_review=review, confidence=conf, frames=self._frames)
        self._go(READY)
        self._go(COOLDOWN)
        self._since, self._gone = now, 0
        return em
