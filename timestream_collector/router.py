"""Cascade: external_adapter (API, when on) -> manual_import -> local_cv (screen reading, the fallback).

Every document goes through the same path: duplicate check (ledger) -> enrich (opt-in) -> compat profile -> contract check ->
atomic .tmp -> .json in the inbox. Rejects go to the adapter's own failed() (state\\rejected\\ or imports\\failed\\).

Screen reads wait, when the API is on:
- A local_cv reading is held for router.ocr_grace_sec so the API (or a hand entry) of the same match can
  replace it. If one arrives, the screen read is dropped: one inbox file per match, from the best source.
- It is sent straight away when the API fails (timeout, 429 backoff, error, bad key, 404), when the grace time
  runs out (API miss), when its mode is in router.ocr_direct_modes (18v18 by default), or when the run ends.
- A draft in state\\drafts\\ that an API or hand entry covers is moved to state\\drafts\\resolved\\.
Timestream keeps the first copy of a match: a screen read that was already sent can't be replaced afterwards.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Callable

from . import compat, contract, inbox
from .adapters.external_adapter import FAILING
from .enrich import Enricher
from .ledger import Ledger, draft_record

ORDER = ("external_adapter", "manual_import", "local_cv")


class Router:
    def __init__(self, adapters: list, box: Path | None, prof: compat.Profile, ledger: Ledger,
                 cfg: dict | None = None, state_dir: Path | None = None, clock: Callable[[], float] = time.time):
        rank = {n: i for i, n in enumerate(ORDER)}
        self.adapters = sorted(adapters, key=lambda a: rank.get(a.name, len(ORDER)))
        self.box, self.prof, self.ledger, self.clock = box, prof, ledger, clock
        self.r = (cfg or {}).get("router") or {}
        self.enricher = Enricher(cfg, Path(state_dir) / "replay_capture" if state_dir else None)
        self.state_dir = Path(state_dir) if state_dir else None
        self.pending: list[tuple[float, object, str, dict]] = []
        self.ext = next((a for a in self.adapters if a.name == "external_adapter"), None)

    # ---- helpers
    @property
    def api_on(self) -> bool:
        return bool(self.ext is not None and self.ext.enabled)

    def _direct(self, doc: dict) -> bool:
        m = doc.get("match") or {}
        modes = {str(x).lower() for x in self.r.get("ocr_direct_modes", ["18v18"])}
        return str(m.get("modeName") or m.get("mode") or "").lower() in modes

    def send(self, a, tag: str, doc: dict) -> bool:
        dup = self.ledger.seen(doc)
        if dup and self.ledger.lacks_code(doc) is None:         # a code for a match sent without one goes through: Timestream adds it
            why = f"already sent ({dup.split(':')[0]}{' ' + dup.split(':')[1] + ' copy' if dup.startswith('same:') else ''})"
            (getattr(a, "skipped", None) or a.failed)(tag, why)
            print(f"[{a.name}] {tag}: not sent, {why}", file=sys.stderr)
            return False
        doc = self.enricher.apply(a, tag, doc)
        try:
            p = inbox.write(doc, self.box, tag, self.prof)
        except contract.ContractError as ex:
            a.failed(tag, str(ex))
            print(f"[{a.name}] {tag}: not sent, {ex}", file=sys.stderr)
            return False
        self.ledger.add(doc, service=self.enricher.via)
        a.committed(tag)
        print(f"[{a.name}] {tag} -> {p}")
        return True

    # ---- one pass
    def run(self, final: bool = False) -> int:
        wrote = 0
        for a in self.adapters:
            for tag, doc in a.poll():
                if a.name == "local_cv" and self.api_on and not final and not self._direct(doc):
                    self.pending.append((self.clock(), a, tag, doc))
                    print(f"[router] {tag}: screen read held up to {int(self.grace)} s for the API copy", file=sys.stderr)
                    continue
                wrote += self.send(a, tag, doc)
        wrote += self.release(final)
        self.resolve_drafts()
        return wrote

    @property
    def grace(self) -> float:
        return float(self.r.get("ocr_grace_sec", 240.0))

    def release(self, final: bool = False) -> int:
        wrote, keep, now = 0, [], self.clock()
        api_down = self.ext is not None and getattr(self.ext, "status", "") in FAILING
        for at, a, tag, doc in self.pending:
            if final or api_down or now - at >= self.grace or not self.api_on:
                if api_down and not final:
                    print(f"[router] API {self.ext.status}: sending the screen read {tag}", file=sys.stderr)
                wrote += self.send(a, tag, doc)   # a copy the API already sent is caught here as a duplicate
            else:
                r = self.ledger.seen(doc)
                if r:   # the API / a hand entry already covered this match while we waited
                    a.skipped(tag, f"replaced by the {r.split(':')[-1]} copy")
                    print(f"[router] {tag}: screen read replaced by the {r.split(':')[-1]} copy", file=sys.stderr)
                else:
                    keep.append((at, a, tag, doc))
        self.pending = keep
        return wrote

    def flush(self) -> int:
        return self.release(final=True)

    def resolve_drafts(self) -> list[Path]:
        if self.state_dir is None:
            return []
        d = self.state_dir / "drafts"
        moved = []
        for p in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                rec = draft_record(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            hit = self.ledger.find(rec, other_than="ocr")
            if hit:
                dest = d / "resolved"
                dest.mkdir(exist_ok=True)
                p.replace(dest / p.name)
                (dest / (p.name + ".why.txt")).write_text(f"covered by the {hit['source']} copy of the same match\n",
                                                         encoding="utf-8")
                print(f"[router] draft {p.name}: covered by the {hit['source']} copy, moved to drafts\\resolved", file=sys.stderr)
                moved.append(dest / p.name)
        return moved
