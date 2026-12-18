"""compat_adapter: shape a document for the validator Timestream's inbox actually has.

- "timestream-2.0.1" (default): mode is Quick Play / Competitive / Other, kind is one of the four v1 kinds.
  18v18 goes in as mode "Other" + modeName "18v18"; screen reads as kind "screen-capture" + method "ocr".
- "confirmed": once Timestream's validator lists more values, put them in collector.json
  ("modes", "kinds") with the names to use ("grind_mode", "ocr_kind"). A value is used only when it is
  in its confirmed list; otherwise that field keeps the 2.0.1 form, so nothing lands in rejected\\.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass

from . import contract


@dataclass(frozen=True)
class Profile:
    name: str
    modes: tuple[str, ...]
    kinds: tuple[str, ...]
    grind_mode: str | None = None   # the native 18v18 mode value, when confirmed
    ocr_kind: str | None = None     # the native OCR kind value, when confirmed


LEGACY = Profile("timestream-2.0.1", contract.MODES, contract.KINDS)


def profile(cfg: dict | None) -> Profile:
    c = (cfg or {}).get("contract") or {}
    if c.get("profile", LEGACY.name) != "confirmed":
        return LEGACY
    modes = tuple(dict.fromkeys([*contract.MODES, *(c.get("modes") or [])]))
    kinds = tuple(dict.fromkeys([*contract.KINDS, *(c.get("kinds") or [])]))
    gm, ok = c.get("grind_mode") or contract.GRIND_MODE_NAME, c.get("ocr_kind") or "ocr"
    return Profile("confirmed", modes, kinds,
                   gm if gm and gm in (c.get("modes") or []) else None,
                   ok if ok and ok in (c.get("kinds") or []) else None)


def apply(doc: dict, prof: Profile = LEGACY) -> dict:
    """Return a copy shaped for `prof`. Documents are always built in the 2.0.1 form first."""
    d = copy.deepcopy(doc)
    m, src = d.get("match") or {}, d.get("source") or {}
    if prof.grind_mode and m.get("mode") == contract.GRIND_MODE and m.get("modeName") == contract.GRIND_MODE_NAME:
        m["mode"] = prof.grind_mode            # modeName stays, for older readers
    if prof.ocr_kind and src.get("kind") == "screen-capture" and src.get("method") == "ocr":
        src["kind"] = prof.ocr_kind
    return d
