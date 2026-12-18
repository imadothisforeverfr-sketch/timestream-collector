"""manual_import: turn hand-written match files in imports\\ into match-ingest.v1 inbox files.

Drop a small JSON file in imports\\ (see imports\\example.json.txt). Only endedAt, mode, result and
heroIds are needed; every other stat is left null. Afterwards the file moves to imports\\sent\\,
or to imports\\failed\\ with a .why.txt. Nothing is deleted.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .. import __version__, contract

ROOT = Path(__file__).resolve().parents[2]


class ManualImport:
    name = "manual_import"
    source_kind = "manual"

    def __init__(self, folder: Path | None = None, own_uid: str = ""):
        self.folder = Path(folder) if folder else ROOT / "imports"
        self.own_uid = str(own_uid or "").strip()
        self._paths: dict[str, Path] = {}

    def poll(self) -> Iterable[tuple[str, dict]]:
        self.folder.mkdir(parents=True, exist_ok=True)
        for p in sorted(self.folder.glob("*.json")):
            tag = p.stem
            self._paths[tag] = p
            try:
                raw = json.loads(p.read_text(encoding="utf-8-sig"))
                yield tag, self.to_doc(raw, self.own_uid)
            except contract.ContractError as ex:
                self.failed(tag, str(ex))
            except (ValueError, KeyError, TypeError) as ex:
                self.failed(tag, f"couldn't read it: {ex}")

    @staticmethod
    def check_own_uid(me: Any, own_uid: str) -> None:
        """A player ID in "me" must be yours (collector.json "own_uid"); it is then dropped, never sent."""
        if not isinstance(me, dict):
            return
        for k, v in me.items():
            if contract.is_uid_key(k) and v not in (None, ""):
                if not own_uid:
                    raise contract.ContractError(f"me.{k} is set but collector.json has no own_uid to check it against")
                if str(v).strip() != own_uid:
                    raise contract.ContractError(f"me.{k} isn't your player ID (a file about another account)")

    @staticmethod
    def to_doc(raw: dict, own_uid: str = "") -> dict:
        ManualImport.check_own_uid(raw.get("me") if raw.get("schema") == contract.SCHEMA else raw, own_uid)
        if raw.get("schema") == contract.SCHEMA:  # already a full contract file: pass it through, minus every player ID
            doc = dict(raw)
            if isinstance(doc.get("me"), dict):
                doc["me"] = {k: v for k, v in doc["me"].items()
                             if not contract.is_uid_key(k) and k not in contract.RETIRED_ME}
            if "proficiency" in doc:   # Timestream's rule: bad rows are skipped, never a reason to reject
                rows, _ = contract.clean_proficiency(doc["proficiency"])
                doc.pop("proficiency")
                if rows:
                    doc["proficiency"] = rows
            if doc.get("lobby"):
                doc["lobby"] = [contract.strip_ids(r) for r in doc["lobby"]]
            m = doc.get("match")
            if isinstance(m, dict) and m.get("mode") not in contract.MODES:  # e.g. "18v18" -> Other + modeName
                mode, name = contract.normalize_mode(m.get("mode"))
                doc["match"] = {**m, "mode": mode, **({"modeName": name} if name and not m.get("modeName") else {})}
            return doc
        me = {k: raw.get(k) for k in (*contract.ME_INTS, "role", "accuracy") if k in raw}
        mode = raw["mode"]
        for k in contract.OWN_SOURCE_ONLY:  # a hand-typed short file can't show these came from your own source
            me.pop(k, None)
        match = {k: raw.get(k) for k in ("matchId", "replayId", "durationSec", "map", "score") if k in raw}
        hero = raw["heroIds"] if isinstance(raw.get("heroIds"), list) else [str(raw["heroId"])]
        return contract.build(source_name="timestream-collector", source_version=__version__,
                              source_kind="manual", ended_at=datetime.fromisoformat(raw["endedAt"]),
                              mode=mode, result=raw["result"], hero_ids=hero, match=match, me=me,
                              events=raw.get("events"), proficiency=raw.get("proficiency"))

    def _move(self, tag: str, sub: str) -> Path | None:
        p = self._paths.pop(tag, None)
        if not p or not p.exists():
            return None
        d = self.folder / sub
        d.mkdir(exist_ok=True)
        to = d / p.name
        if to.exists():
            to = d / f"{p.stem}-{datetime.now():%H%M%S%f}{p.suffix}"
        shutil.move(str(p), to)
        return to

    def committed(self, tag: str) -> None:
        self._move(tag, "sent")

    def failed(self, tag: str, why: str) -> None:
        to = self._move(tag, "failed")
        if to:
            to.with_name(to.name + ".why.txt").write_text(why + "\n", encoding="utf-8")
