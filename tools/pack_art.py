"""Builds timestream_collector/data from this PC's calibration folder: the labelled hero pictures (small crops of the
game's hero art) as one array file, and the measured screen layout. Look at the pictures before you publish: nothing in
them may show a player's name. SKIP / BLANK hold the ones where a name reached into the crop.

    .venv\\Scripts\\python tools\\pack_art.py"""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timestream_collector.local_cv import calibration, heroart, pngio  # noqa: E402
from timestream_collector.local_cv.digits import resize  # noqa: E402
from timestream_collector.local_cv.parse import hero_by_id  # noqa: E402

SKIP = {"feed/the punisher.2.png"}
BLANK = {"strip/moon knight.1.png": 18, "strip/winter soldier.lord.png": 20, "strip/white fox.lord.png": 20}       # this many columns from the left are painted over
SIZE = {"strip": (heroart.STRIP_W, heroart.STRIP_H),
        "feed": (heroart.FEED_W + 2 * heroart.FEED_PAD[0], heroart.FEED_H + 2 * heroart.FEED_PAD[1])}


def main() -> None:
    out = ROOT / "timestream_collector" / "data"
    arrays = {}
    for kind, (w, h) in SIZE.items():
        pics, ids = [], []
        for f in sorted((ROOT / "calibration" / "art" / kind).glob("*.png")):
            if f"{kind}/{f.name}" in SKIP:
                continue
            name = f.name.split(".")[0]
            hero = hero_by_id(name) or calibration._hero_exact(name)
            if not hero:
                sys.exit(f"{f.name}: no such hero")
            fr = pngio.read(f)
            a = np.frombuffer(fr.bgra, np.uint8).reshape(fr.height, fr.width, 4)[..., :3]
            a = np.array(resize(a, w, h).clip(0, 255).round(), np.uint8)
            n = BLANK.get(f"{kind}/{f.name}")
            if n:
                a[:, :n] = a[:, n:n + 1]
            pics.append(a)
            ids.append(hero["id"])
        arrays[kind], arrays[kind + "_ids"] = np.stack(pics), np.array(ids)
    out.mkdir(exist_ok=True)
    np.savez_compressed(out / "heroart.npz", **arrays)
    for p in (ROOT / "calibration" / "profiles").iterdir():
        d = calibration.Profile(ROOT / "calibration", p.name).load()
        if (d.get("check") or {}).get("passed"):
            to = out / "calibration" / "profiles" / p.name
            to.mkdir(parents=True, exist_ok=True)
            (to / calibration.CAL).write_text(json.dumps(d, indent=1), encoding="utf-8")
    print({k: len(v) for k, v in arrays.items()}, len(set(arrays["strip_ids"]) | set(arrays["feed_ids"])), "heroes")


if __name__ == "__main__":
    main()
