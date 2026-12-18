"""Command line: --sample, --once, --watch, --status, --validate."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__, contract, inbox, sample
from .adapters import REGISTRY


def run_adapters(names: list[str], box: Path | None) -> int:
    wrote = 0
    for n in names:
        a = REGISTRY[n]()
        for tag, doc in a.poll():
            try:
                p = inbox.write(doc, box, tag)
            except contract.ContractError as ex:
                a.failed(tag, str(ex))
                print(f"[{n}] {tag}: not sent, {ex}", file=sys.stderr)
                continue
            a.committed(tag)
            wrote += 1
            print(f"[{n}] {tag} -> {p}")
    return wrote


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="collector", description="Feeds Timestream through its match-ingest.v1 inbox.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sample", action="store_true", help="write one valid test file to the inbox")
    g.add_argument("--once", action="store_true", help="run the adapters once")
    g.add_argument("--watch", action="store_true", help="run the adapters every --interval seconds")
    g.add_argument("--status", action="store_true", help="list waiting / done / rejected files in the inbox")
    g.add_argument("--validate", metavar="FILE", help="check a JSON file against the contract without sending it")
    ap.add_argument("--inbox", type=Path, help=r"inbox folder (default %%AppData%%\Timestream\inbox)")
    ap.add_argument("--adapter", action="append", choices=sorted(REGISTRY), help="adapter(s) to run (default manual_import)")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between --watch polls")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    names = a.adapter or ["manual_import"]
    try:
        if a.sample:
            print(inbox.write(sample.make(), a.inbox, "sample"))
        elif a.validate:
            contract.validate(json.loads(Path(a.validate).read_text(encoding="utf-8-sig")))
            print("ok")
        elif a.status:
            print(json.dumps(inbox.status(a.inbox), indent=2))
        elif a.once:
            print(f"{run_adapters(names, a.inbox)} file(s) sent")
        else:
            print(f"watching with {', '.join(names)} every {a.interval:g}s (Ctrl+C to stop)")
            while True:
                run_adapters(names, a.inbox)
                time.sleep(a.interval)
    except KeyboardInterrupt:
        return 0
    except (contract.ContractError, inbox.InboxError, ValueError, OSError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 1
    return 0
