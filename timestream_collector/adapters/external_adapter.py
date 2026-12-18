"""external_adapter: placeholder for a future bridge from another tool you run yourself.

Whatever it reads must be an allowed source (see Timestream's INGEST_CONTRACT.md, "What this
contract never allows"). It must leave server-only stats null unless that source really has them,
and must never pass on other players' UIDs. Not built yet: poll() finds nothing.
"""
from __future__ import annotations

from typing import Iterable


class ExternalAdapter:
    name = "external_adapter"
    source_kind = "other"

    def poll(self) -> Iterable[tuple[str, dict]]:
        return []

    def committed(self, tag: str) -> None:
        pass

    def failed(self, tag: str, why: str) -> None:
        pass
