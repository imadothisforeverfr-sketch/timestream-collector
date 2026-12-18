"""The adapter interface. An adapter only produces match-ingest.v1 dicts; it never writes to the inbox itself."""
from __future__ import annotations

from typing import Iterable, Protocol


class Adapter(Protocol):
    name: str          # registry key, e.g. "manual_import"
    source_kind: str   # one of contract.KINDS

    def poll(self) -> Iterable[tuple[str, dict]]:
        """Yield (tag, document) for every finished match found since the last poll."""
        ...

    def committed(self, tag: str) -> None:
        """Called after the document for `tag` is safely in the inbox."""
        ...

    def failed(self, tag: str, why: str) -> None:
        """Called when a document didn't pass the contract checks."""
        ...
