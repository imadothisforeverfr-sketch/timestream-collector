"""compat_adapter: shape a document for the validator Timestream's inbox actually has.

Documents are always built in the 2.0.1 form; the profile then upgrades what the inbox accepts:
- "timestream-2.0.1" (default, any Timestream build): modes Quick Play / Competitive / Other, kinds
  screen-capture / manual / replay-review / other. 18v18 = mode "Other" + modeName "18v18"; screen reads =
  kind "screen-capture" + method "ocr"; API files = kind "other" + method "api".
- "confirmed" (Timestream with the 2026-12-18 contract): mode "18v18", kind "ocr" for screen reads and kind
  "external_adapter" for API files (the confirmed lists are built in; collector.json "modes" / "kinds" can
  narrow or extend them). A value is used only when it is in its list, so nothing lands in rejected\\.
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
    api_kind: str | None = None     # the native API kind value, when confirmed
    extras: bool = False            # the enrich.py fields; an older inbox gets the match without them


LEGACY = Profile("timestream-2.0.1", contract.MODES, contract.KINDS)


def profile(cfg: dict | None) -> Profile:
    c = (cfg or {}).get("contract") or {}
    if c.get("profile", LEGACY.name) != "confirmed":
        return LEGACY
    lm = tuple(c["modes"]) if c.get("modes") is not None else contract.CONFIRMED_MODES   # None: built-in list
    lk = tuple(c["kinds"]) if c.get("kinds") is not None else contract.CONFIRMED_KINDS
    modes = tuple(dict.fromkeys([*contract.MODES, *lm]))
    kinds = tuple(dict.fromkeys([*contract.KINDS, *lk]))
    gm = c.get("grind_mode") or contract.GRIND_MODE_NAME
    ok = c.get("ocr_kind") or contract.OCR_KIND
    ak = c.get("api_kind") or contract.API_KIND
    return Profile("confirmed", modes, kinds, gm if gm in lm else None, ok if ok in lk else None,
                   ak if ak in lk else None, extras=True)


def apply(doc: dict, prof: Profile = LEGACY) -> dict:
    """Return a copy shaped for `prof`."""
    d = copy.deepcopy(doc)
    m, src = d.get("match") or {}, d.get("source") or {}
    if not prof.extras:
        for k in contract.EXTRA_ME:
            (d.get("me") or {}).pop(k, None)
    if prof.grind_mode and m.get("mode") == contract.GRIND_MODE and m.get("modeName") == contract.GRIND_MODE_NAME:
        m["mode"] = prof.grind_mode            # modeName stays, for older readers
    if prof.ocr_kind and src.get("kind") == "screen-capture" and src.get("method") == "ocr":
        src["kind"] = prof.ocr_kind
    if prof.api_kind and src.get("kind") == "other" and src.get("method") == "api":
        src["kind"] = prof.api_kind
    return d
