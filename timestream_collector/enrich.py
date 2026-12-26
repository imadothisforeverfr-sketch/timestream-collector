"""Facts added to a match just before it goes to the inbox. Off unless collector.json says "enrich": {"enabled": true},
or for the last one "replay_service": {"enabled": true} with an address and a key.

- abilities: which of your abilities made each final hit and which ability got you, off the kill feed (local_cv).
- replay_files: your own saved replay file of the match, when the game leaves one (replay_parser; nothing decodes one yet).
- replay_service: the same numbers and your kills, deaths, ults and fights, from a service asked by replay ID.

Only empty fields are filled, nothing read before is changed, and trouble here never costs the match: it goes out as it was.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

from . import contract, replay_parser
from .adapters.replay_service_adapter import ReplayServiceAdapter


class Enricher:
    def __init__(self, cfg: dict | None = None, captures: Path | None = None):
        c = (cfg or {}).get("enrich") or {}
        self.on = c.get("enabled") is True
        self.abilities = self.on and c.get("abilities", True) is True
        self.files = self.on and c.get("replay_files", True) is True
        self.captures = captures
        self.service = s if (s := ReplayServiceAdapter(cfg)).enabled else None
        self.via: list[str] = []                         # what the service added to the last match, for the ledger
        self.folder = Path(c["replay_folder"]) if c.get("replay_folder") else None

    def apply(self, a, tag: str, doc: dict) -> dict:
        """The document with what could be added, or the same object when there was nothing."""
        self.via = []
        if self.service is not None:
            doc = self._file_or_screen(a, tag, doc) if self.on else doc
            return self._service(tag, doc)
        return self._file_or_screen(a, tag, doc) if self.on else doc

    def _service(self, tag: str, doc: dict) -> dict:
        try:
            got = self.service.fetch(tag, doc)
            me = doc.get("me") or {}
            add = {k: v for k, v in (got.get("me") or {}).items() if me.get(k) is None}
            ev = got.get("events") if not doc.get("events") else None
            if not add and not ev:
                return doc
            out = copy.deepcopy(doc)
            out["me"].update(add)
            contract.check_extras(out["me"])
            if ev:
                out["events"] = ev
        except Exception as ex:              # noqa: BLE001
            print(f"[enrich] {tag}: replay_service left out, {type(ex).__name__}", file=sys.stderr)
            return doc
        self.via = [*add, *(["events"] if ev else [])]
        return out

    def _file_or_screen(self, a, tag: str, doc: dict) -> dict:
        add: dict = {}
        for name, on, get in (("abilities", self.abilities, self._abilities), ("replay_files", self.files, self._file)):
            try:
                add.update(get(a, tag, doc) if on else {})
            except Exception as ex:          # noqa: BLE001
                print(f"[enrich] {tag}: {name} left out, {type(ex).__name__}: {ex}", file=sys.stderr)
        me = doc.get("me") or {}
        add = {k: v for k, v in add.items() if v and me.get(k) is None}
        if not add:
            return doc
        out = copy.deepcopy(doc)
        out["me"].update(add)
        try:
            contract.check_extras(out["me"])
        except contract.ContractError as ex:
            print(f"[enrich] {tag}: left out, {ex}", file=sys.stderr)
            return doc
        return out

    @staticmethod
    def _abilities(a, tag: str, doc: dict) -> dict:
        return dict((getattr(a, "facts", None) or {}).get(tag) or {})

    def _file(self, a, tag: str, doc: dict) -> dict:
        p, folder = replay_parser.find(doc, self.folder), self.folder
        if p is None and replay_parser.DECODERS:      # a copy made by hand, by replay ID; without a reader there is nothing to gain
            folder = self.captures or replay_parser.capture_folder()
            p = replay_parser.captured(doc, folder)
        if p is None:
            return {}
        r = replay_parser.read(p, folder)
        print(f"[enrich] {tag}: a replay file of this match is there ({r['kind']}, {r['bytes']} bytes): {r['note'] or r['status']}", file=sys.stderr)
        heroes = lambda k, f: [{"heroId": h, f: n} for h, n in (r["data"][k] or {}).items()]   # noqa: E731
        return {"healingReceivedBySource": heroes("healingReceivedBySource", "healing"), "damageByEnemy": heroes("damageByEnemy", "damage"),
                "damageByAbility": [{"name": x, "damage": n} for x, n in (r["data"]["damageByAbility"] or {}).items()]}
