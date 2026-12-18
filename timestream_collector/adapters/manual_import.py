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
from typing import Iterable

from .. import __version__, contract

ROOT = Path(__file__).resolve().parents[2]


class ManualImport:
    name = "manual_import"
    source_kind = "manual"

    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder) if folder else ROOT / "imports"
        self._paths: dict[str, Path] = {}

    def poll(self) -> Iterable[tuple[str, dict]]:
        self.folder.mkdir(parents=True, exist_ok=True)
        for p in sorted(self.folder.glob("*.json")):
            tag = p.stem
            self._paths[tag] = p
            try:
                raw = json.loads(p.read_text(encoding="utf-8-sig"))
                yield tag, self.to_doc(raw)
            except (ValueError, KeyError, TypeError) as ex:
                self.failed(tag, f"couldn't read it: {ex}")

    @staticmethod
    def to_doc(raw: dict) -> dict:
        if raw.get("schema") == contract.SCHEMA:  # already a full contract file: pass it through, minus lobby UIDs
            doc = dict(raw)
            if doc.get("lobby"):
                doc["lobby"] = [contract.strip_ids(r) for r in doc["lobby"]]
            return doc
        me = {k: raw.get(k) for k in (*contract.ME_INTS, "role", "accuracy") if k in raw}
        for k in contract.SERVER_ONLY:  # a hand-typed file can't know these
            me.pop(k, None)
        match = {k: raw.get(k) for k in ("matchId", "replayId", "durationSec", "map", "score") if k in raw}
        hero = raw["heroIds"] if isinstance(raw.get("heroIds"), list) else [str(raw["heroId"])]
        return contract.build(source_name="timestream-collector", source_version=__version__,
                              source_kind="manual", ended_at=datetime.fromisoformat(raw["endedAt"]),
                              mode=raw["mode"], result=raw["result"], hero_ids=hero, match=match, me=me,
                              events=raw.get("events"))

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
