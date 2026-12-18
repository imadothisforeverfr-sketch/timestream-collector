"""local_cv: placeholder for a screen-pixel reader of the end-of-match scoreboard.

Allowed inputs (Timestream's contract): what is drawn on your own screen. Never game files,
memory, logs or process internals, never Overwolf, never scraping or unofficial APIs.
Not built yet: poll() finds nothing, so --once / --watch with this adapter are safe no-ops.
"""
from __future__ import annotations

from typing import Iterable


class LocalCV:
    name = "local_cv"
    source_kind = "screen-capture"

    def poll(self) -> Iterable[tuple[str, dict]]:
        return []

    def committed(self, tag: str) -> None:
        pass

    def failed(self, tag: str, why: str) -> None:
        pass
