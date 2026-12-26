"""Builds timestream_collector/data/abilityart.npz: the shape of every ability icon, from the pictures of the official hero
pages that Timestream keeps (data\\data.json, data\\assets). Only reads there. Run it again when a hero or an icon is new.

    .venv\\Scripts\\python tools\\pack_abilities.py [Timestream's data folder]"""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timestream_collector.local_cv import pngio  # noqa: E402
from timestream_collector.local_cv.parse import hero_by_id  # noqa: E402

SOLID = 90          # the diamond behind an icon is fainter than this, the icon itself is solid


def alpha(file: Path) -> np.ndarray:
    fr = pngio.decode(file.read_bytes(), alpha=True)
    return np.frombuffer(fr.bgra, np.uint8).reshape(fr.height, fr.width, 4)[..., 3].astype(np.float32)


def main(data: Path) -> None:
    ids, names, shapes, bad = [], [], [], []
    for h in json.loads((data / "data.json").read_text(encoding="utf-8"))["heroes"]:
        by_icon: dict[str, list[str]] = {}
        for a in h["abil"]:
            if a.get("ic") and (data / a["ic"]).exists() and hero_by_id(h["id"]):
                by_icon.setdefault(a["ic"], []).append(a["n"])
        for ic, ns in by_icon.items():
            m = np.clip(alpha(data / ic) - SOLID, 0, 255 - SOLID) * 255 / (255 - SOLID)
            ys, xs = np.where(m > 0)
            if not len(ys) or m.mean() > 200:
                bad.append(f"{h['name']}: {ns[0]}")
                continue
            ids.append(h["id"])
            names.append(min(ns, key=len))                 # one icon for several forms: the plain name
            shapes.append(np.uint8(m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]))
    H, W = (max(s.shape[i] for s in shapes) for i in (0, 1))
    pack = np.zeros((len(shapes), H, W), np.uint8)
    for p, s in zip(pack, shapes):
        p[:s.shape[0], :s.shape[1]] = s
    out = ROOT / "timestream_collector" / "data" / "abilityart.npz"
    np.savez_compressed(out, ids=np.array(ids), names=np.array(names), sizes=np.array([s.shape for s in shapes]), shapes=pack)
    print(f"{len(ids)} icons of {len(set(ids))} heroes, {out.stat().st_size // 1024} KB; left out: {bad or 'none'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "Timestream" / "data")
