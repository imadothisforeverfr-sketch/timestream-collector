"""Atomic writes into Timestream's inbox: name.json.tmp first (same folder), then rename to name.json."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import contract


class InboxError(OSError):
    pass


def default_inbox() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Timestream" / "inbox"


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-.")[:40] or "match"


def prepare(inbox: Path | None) -> Path:
    inbox = Path(inbox) if inbox else default_inbox()
    if inbox.exists() and not inbox.is_dir():
        raise InboxError(f"inbox path is a file, not a folder: {inbox}")
    try:
        inbox.mkdir(parents=True, exist_ok=True)
    except OSError as ex:
        raise InboxError(f"can't create the inbox folder {inbox}: {ex.strerror or ex}") from None
    return inbox


def write(doc: dict, inbox: Path | None = None, tag: str = "match", profile=None) -> Path:
    """Check the document, then publish it to the inbox in one rename. Returns the final path.

    Contract errors are raised before anything touches the disk. If the write or rename fails,
    the .tmp file is removed, so the inbox never holds a half-written file.
    """
    from .compat import LEGACY, apply
    prof = profile or LEGACY
    doc = apply(doc, prof)
    contract.validate(doc, modes=prof.modes, kinds=prof.kinds)
    data = contract.dumps(doc).encode("utf-8")
    inbox = prepare(inbox)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    # a short random part keeps names unique even for several writes in the same second
    final = inbox / f"{stamp}-{_safe(tag)}-{uuid.uuid4().hex[:8]}.json"
    tmp = final.with_name(final.name + ".tmp")  # the watcher ignores anything not ending in .json
    try:
        with open(tmp, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)  # same folder, same volume: an atomic rename on Windows (MoveFileEx)
    except BaseException as ex:
        try:
            tmp.unlink()
        except OSError:
            pass
        if isinstance(ex, OSError):
            raise InboxError(f"couldn't write to the inbox {inbox}: {ex.strerror or ex}") from ex
        raise
    return final


def status(inbox: Path | None = None) -> dict[str, list[str]]:
    inbox = Path(inbox) if inbox else default_inbox()
    out: dict[str, list[str]] = {}
    for name, d in (("waiting", inbox), ("done", inbox / "done"), ("rejected", inbox / "rejected")):
        out[name] = sorted(p.name for p in d.glob("*.json")) if d.is_dir() else []
    out["tmp_leftovers"] = sorted(p.name for p in inbox.glob("*.tmp")) if inbox.is_dir() else []
    return out
