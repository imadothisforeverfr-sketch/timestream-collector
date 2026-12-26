"""Command line: --import-me, --sample, --once, --watch, --status, --validate, --inspect-replay, --calibrate, --calibration-check."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__, auto, baseline, compat, config, contract, inbox, sample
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
    g.add_argument("--import-me", metavar="ID", nargs="?", const="", help="once: your own past games, ranks and usual numbers from your public "
                   "rivalstracker page and RivalsData (ID = your player ID; left out: TIMESTREAM_COLLECTOR_UID or own_uid)")
    ap.add_argument("--again", action="store_true", help="with --import-me: fetch it once more")
    g.add_argument("--status", action="store_true", help="list waiting / done / rejected files")
    g.add_argument("--validate", metavar="FILE", help="check a JSON file against the contract without sending it")
    g.add_argument("--inspect-replay", metavar="PATH", type=Path,
                   help="say what your own replay file or export is and what can be read from it (read only, nothing sent)")
    g.add_argument("--calibrate", action="store_true",
                   help="in-match reading: measure calibration\\profiles\\<profile>\\mid_match_ref.png (writes nothing to the inbox)")
    g.add_argument("--calibration-check", action="store_true",
                   help="in-match reading: dry run on the profile's checks\\*.png frames; live events need this to pass")
    ap.add_argument("--inbox", type=Path, help=r"inbox folder (default %%AppData%%\Timestream\inbox)")
    ap.add_argument("--adapter", action="append", choices=sorted(REGISTRY), help="adapter(s) to run (default manual_import)")
    ap.add_argument("--interval", type=float, help="seconds between --watch polls (default: local_cv.interval_sec)")
    ap.add_argument("--timing", action="store_true", help="with --watch: print what each poll cost (grab, OCR, in-match reading)")
    ap.add_argument("--with-game", action="store_true",
                    help="with --watch: end by itself when Marvel Rivals closes, and write to state\\auto.log (Timestream starts it this way)")
    ap.add_argument("--image", type=Path, help="local_cv: read this saved screenshot instead of the screen")
    ap.add_argument("--config", type=Path, help="settings file (default collector.json)")
    ap.add_argument("--profile", help="calibration profile <width>x<height>@<scale>, e.g. 1920x1080@100 (default: the game window's)")
    ap.add_argument("--out", type=Path, help="calibration crops and dry-run files (default out\\ here; never the inbox)")
    ap.add_argument("--state", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--max-polls", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    try:
        cfg = config.load(a.config)
        prof = compat.profile(cfg)
        state = a.state or config.ROOT / "state"
        if a.watch and not auto.only_one():
            print("another collector is already watching", file=sys.stderr)
            return auto.ALREADY
        if a.watch and a.with_game:
            auto.log_to(state / "auto.log")
        held = cfg.get("send", True) is not True and a.inbox is None      # "send": false in collector.json
        box = state / "held" if held else a.inbox
        if held and (a.sample or a.once or a.watch):
            print(f"sending is off (\"send\": false in collector.json): files go to {box}, not to Timestream", file=sys.stderr)
        if a.sample:
            print(inbox.write(sample.make(), box, "sample", prof))
        elif a.validate:
            doc = json.loads(Path(a.validate).read_text(encoding="utf-8-sig"))
            contract.validate(compat.apply(doc, prof), modes=prof.modes, kinds=prof.kinds)
            print("ok")
        elif a.inspect_replay:
            from . import replay_parser
            print(json.dumps(replay_parser.read(a.inspect_replay), indent=2))
        elif a.calibrate or a.calibration_check:
            return calibration_cmd(a, cfg)
        elif a.import_me is not None:
            return import_me(a, cfg, state)
        elif a.status:
            print(json.dumps(status(a.inbox, state), indent=2))
        else:
            # external_adapter does nothing (no network) until external.enabled + api_key + own_uid are set
            names = a.adapter or (["external_adapter", "manual_import", "local_cv"] if a.watch
                                  else ["external_adapter", "manual_import"])
            if a.image and "local_cv" not in names:
                names = ["local_cv", *names]
            adapters = make_adapters(names, cfg, state, a.image)
            ledger = Ledger(box if held else state, float(cfg["router"]["match_window_sec"]))
            router = Router(adapters, box, prof, ledger, cfg, state)
            ext = router.ext
            if ext is not None and not ext.enabled and "external_adapter" in (a.adapter or []):
                print(f"[external_adapter] off: {ext.why_off()}", file=sys.stderr)
            if a.once:
                print(f"{router.run(final=True)} file(s) sent")
            else:
                interval = a.interval if a.interval is not None else float(cfg["local_cv"]["interval_sec"])
                active = [x.name for x in router.adapters if x.name != "external_adapter" or router.api_on]
                print(f"watching with {', '.join(active)} every {interval:g}s (Ctrl+C to stop)")
                try:
                    watch(router, interval, max_polls=a.max_polls, timing=a.timing,
                          stop=auto.GameGone() if a.with_game else None)
                finally:
                    router.flush()   # held screen reads are sent, not lost
    except KeyboardInterrupt:
        return 0
    except ImportError as ex:
        print(f"error: {ex.name or ex} isn't installed; for local_cv run: .venv\\Scripts\\python -m pip install -r requirements-cv.txt", file=sys.stderr)
        return 1
    except (contract.ContractError, inbox.InboxError, ValueError, OSError, RuntimeError) as ex:   # CalibrationError too
        print(f"error: {ex}", file=sys.stderr)
        return 1
    return 0


def import_me(a, cfg: dict, state: Path, fetch=baseline.get, ask=baseline.post) -> int:
    """--import-me: one time. Writes state\\baseline.json; the last line is a small JSON answer for Timestream's own screen."""
    uid = a.import_me or os.environ.get("TIMESTREAM_COLLECTOR_UID") or cfg.get("own_uid") or ""
    b, fresh = baseline.run(uid, state, fetch, again=a.again, ask=ask)
    print(json.dumps({"ok": True, "fresh": fresh, "games": len(b["games"]), "seasons": len(b["seasons"]), "from": b["from"],
                      "heroes": len({h for part in b["heroes"].values() for h in part})}))
    return 0


def watch(router, interval: float, max_polls: int | None = None, stop=None, timing: bool = False) -> int:
    """Poll every `interval` seconds, counted from the START of each poll (a slow poll doesn't push the next one
    back), or sooner when an adapter asks (local_cv once the end-of-match banner / scoreboard is up)."""
    n = 0
    while max_polls is None or n < max_polls:
        t0 = time.monotonic()
        router.run()
        n += 1
        if timing:
            for x in router.adapters:
                if getattr(x, "timing", None):
                    print(f"[timing] {x.name}: " + ", ".join(f"{k} {v:.0f} ms" for k, v in x.timing.items())
                          + f", poll {1000 * (time.monotonic() - t0):.0f} ms", file=sys.stderr)
        if (stop and stop()) or (max_polls is not None and n >= max_polls):
            break
        wait = min([interval] + [d for x in router.adapters
                                 if (d := (getattr(x, "next_delay", None) or (lambda: None))()) is not None])
        time.sleep(max(0.0, wait - (time.monotonic() - t0)))
    return n


def calibration_cmd(a, cfg: dict, ocr=None) -> int:
    """--calibrate / --calibration-check. Prints a JSON report; exit 1 when the check fails."""
    from .local_cv import calibration, live
    lc = {**live.DEFAULTS, **(cfg["local_cv"].get("live") or {})}
    base = calibration.root(lc)
    key = a.profile or (lc["profile"] if lc["profile"] not in (None, "", "auto") else None)
    if not key:
        from .local_cv import capture
        rect = capture.find_window(cfg["local_cv"]["window_title"])
        if not rect:
            raise calibration.CalibrationError("give --profile <width>x<height>@<scale> (the game window isn't open to read it from)")
        key, note = calibration.resolve_key(base, rect[2], rect[3], capture.window_scale())
        if note:
            print(note, file=sys.stderr)
    prof = calibration.Profile(base, key)
    if not prof.cal_path.exists():
        prof.save(calibration.template(key))
        (prof.dir / "portraits").mkdir(exist_ok=True)
        (prof.dir / "checks").mkdir(exist_ok=True)
        print(f"made {prof.dir} (calibration.json, portraits\\, checks\\)", file=sys.stderr)
    if ocr is None:
        try:
            from .local_cv.ocr import WinOcr
            ocr = WinOcr()
        except (ImportError, RuntimeError) as ex:
            if a.calibration_check:
                raise
            print(f"[calibrate] {ex}: kill-feed text not measured", file=sys.stderr)
    me = cfg["local_cv"].get("my_name") or ""
    if a.calibrate:
        rep = calibration.calibrate(base, key, ocr, me, a.out)
        print(json.dumps(rep, indent=2))
        return 0
    rep = calibration.check(base, key, ocr, me, a.out)
    print(json.dumps(rep, indent=2))
    print("PASSED: live events may be turned on for " + key if rep["passed"] else "FAILED: live events stay off for " + key,
          file=sys.stderr)
    return 0 if rep["passed"] else 1

