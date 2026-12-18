"""Command line: --sample, --once, --watch, --status, --validate."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__, compat, config, contract, inbox, sample
from .adapters import REGISTRY
from .ledger import Ledger
from .router import Router


def make_adapters(names: list[str], cfg: dict, state: Path, image: Path | None = None) -> list:
    out = []
    for n in names:
        if n not in REGISTRY:
            continue
        if n == "manual_import":
            out.append(REGISTRY[n](own_uid=cfg.get("own_uid") or ""))
        elif n in ("local_cv", "external_adapter"):
            kw = {"image": image} if n == "local_cv" else {}
            out.append(REGISTRY[n](cfg, state_dir=state, **kw))
        else:
            out.append(REGISTRY[n]())
    return out


def run_adapters(adapters: list, box: Path | None, prof: compat.Profile, ledger: Ledger) -> int:
    """One pass with nothing held back (kept for callers and tests that run adapters directly)."""
    return Router(adapters, box, prof, ledger).run(final=True)


def status(box: Path | None, state: Path) -> dict:
    s = inbox.status(box)
    for sub in ("drafts", "rejected"):
        d = state / sub
        s[f"collector_{sub}"] = sorted(p.name for p in d.glob("*.json")) if d.is_dir() else []
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="collector", description="Feeds Timestream through its match-ingest.v1 inbox.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sample", action="store_true", help="write one valid test file to the inbox")
    g.add_argument("--once", action="store_true", help="run the adapters once")
    g.add_argument("--watch", action="store_true", help="run the adapters every few seconds")
    g.add_argument("--status", action="store_true", help="list waiting / done / rejected files")
    g.add_argument("--validate", metavar="FILE", help="check a JSON file against the contract without sending it")
    ap.add_argument("--inbox", type=Path, help=r"inbox folder (default %%AppData%%\Timestream\inbox)")
    ap.add_argument("--adapter", action="append", choices=sorted(REGISTRY), help="adapter(s) to run (default manual_import)")
    ap.add_argument("--interval", type=float, help="seconds between --watch polls (default: local_cv.interval_sec)")
    ap.add_argument("--image", type=Path, help="local_cv: read this saved screenshot instead of the screen")
    ap.add_argument("--config", type=Path, help="settings file (default collector.json)")
    ap.add_argument("--state", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--max-polls", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    try:
        cfg = config.load(a.config)
        prof = compat.profile(cfg)
        state = a.state or config.ROOT / "state"
        if a.sample:
            print(inbox.write(sample.make(), a.inbox, "sample", prof))
        elif a.validate:
            doc = json.loads(Path(a.validate).read_text(encoding="utf-8-sig"))
            contract.validate(compat.apply(doc, prof), modes=prof.modes, kinds=prof.kinds)
            print("ok")
        elif a.status:
            print(json.dumps(status(a.inbox, state), indent=2))
        else:
            # external_adapter does nothing (no network) until external.enabled + api_key + own_uid are set
            names = a.adapter or (["external_adapter", "manual_import", "local_cv"] if a.watch
                                  else ["external_adapter", "manual_import"])
            if a.image and "local_cv" not in names:
                names = ["local_cv", *names]
            adapters = make_adapters(names, cfg, state, a.image)
            ledger = Ledger(state, float(cfg["router"]["match_window_sec"]))
            router = Router(adapters, a.inbox, prof, ledger, cfg, state)
            ext = router.ext
            if ext is not None and not ext.enabled and "external_adapter" in (a.adapter or []):
                print(f"[external_adapter] off: {ext.why_off()}", file=sys.stderr)
            if a.once:
                print(f"{router.run(final=True)} file(s) sent")
            else:
                interval = a.interval if a.interval is not None else float(cfg["local_cv"]["interval_sec"])
                active = [x.name for x in router.adapters if x.name != "external_adapter" or router.api_on]
                print(f"watching with {', '.join(active)} every {interval:g}s (Ctrl+C to stop)")
                n = 0
                try:
                    while a.max_polls is None or n < a.max_polls:
                        router.run()
                        n += 1
                        if a.max_polls is None or n < a.max_polls:
                            time.sleep(interval)
                finally:
                    router.flush()   # held screen reads are sent, not lost
    except KeyboardInterrupt:
        return 0
    except ImportError as ex:
        print(f"error: {ex.name or ex} isn't installed; for local_cv run: .venv\\Scripts\\python -m pip install -r requirements-cv.txt", file=sys.stderr)
        return 1
    except (contract.ContractError, inbox.InboxError, ValueError, OSError, RuntimeError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 1
    return 0
