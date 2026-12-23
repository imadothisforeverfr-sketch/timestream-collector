"""Makes the kill feed's pictures of Lord icons (the picture a hero gets at Lord proficiency) from the icons themselves,
for tools\\pack_art.py. Give it a folder of 150 x 150 PNG files named Lord_Icon_<Hero>.png, for example from the
Marvel Rivals Wiki's Avatars page (https://marvelrivals.fandom.com/wiki/Avatars). It downloads nothing itself.

    .venv\\Scripts\\python tools\\lord_art.py <folder>

The game draws the icon at two sizes, 0.30 and 0.45 of those files, in nearly the same place for every hero; WINDOWS are
those places, spread enough for the matcher's own search to cover the rest. Measured on 13 captured Lord icons: 12 named
from these pictures alone, none wrongly."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timestream_collector.local_cv import board, calibration, heroart, pngio  # noqa: E402
from timestream_collector.local_cv.digits import resize  # noqa: E402
from timestream_collector.local_cv.parse import hero_by_id  # noqa: E402

SIZE = 150
WINDOWS = [(.30, 5, 8), (.30, 5, 13), (.30, 11, 8), (.30, 11, 13), (.45, 11, 23), (.45, 11, 28), (.45, 17, 25)]
BEHIND = (40, 20, 110)               # what shows through; the matcher takes flat background away
LOOKS = {"bruce banner": "hulk", "hero hulk": "hulk", "monster hulk": "hulk", "magik darkchild": "magik",
         "lady loki": "loki", "gorr": "gorr the god butcher", "the hood gun demon": "the hood",
         "white fox kumiho": "white fox", "cloak": "cloak & dagger", "dagger": "cloak & dagger"}


def windows(bgra: np.ndarray) -> list[np.ndarray]:
    a = bgra.astype(np.float32)
    al = a[..., 3:] / 255
    a = a[..., :3] * al + np.array(BEHIND, np.float32) * (1 - al)
    px, py = heroart.FEED_PAD
    out = []
    for z, x, y in WINDOWS:
        s = int(round(SIZE * z))
        b = resize(a, s * 4, s * 4).reshape(s, 4, s, 4, 3).mean((1, 3))
        b = np.pad(b, ((30, 30), (40, 40), (0, 0)), mode="edge")
        y, x = y + 30 - py, x + 40 - px
        out.append(b[y:y + heroart.FEED_H + 2 * py, x:x + heroart.FEED_W + 2 * px].clip(0, 255).round().astype(np.uint8))
    return out


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    to, heroes = ROOT / "calibration" / "art" / "feed", set()
    to.mkdir(parents=True, exist_ok=True)
    for f in sorted(Path(sys.argv[1]).glob("Lord_Icon_*.png")):
        look = f.stem[len("Lord_Icon_"):].replace("_", " ").lower().replace(" and ", " & ")
        name = LOOKS.get(look, look)
        hero = hero_by_id(name) or calibration._hero_exact(name)
        if not hero:
            sys.exit(f"{f.name}: no such hero")
        fr = pngio.read(f)
        if (fr.width, fr.height) != (SIZE, SIZE):
            sys.exit(f"{f.name}: {fr.width} x {fr.height}, not {SIZE} x {SIZE}")
        for i, w in enumerate(windows(np.frombuffer(fr.bgra, np.uint8).reshape(SIZE, SIZE, 4)), 1):
            pic = board.to_frame(w)
            pngio.write(to / f"{name}.icon-{look.replace(' ', '-')}-{i}.png", pic, (0, 0, pic.width, pic.height))
        heroes.add(hero["id"])
    print(len(heroes), "heroes")


if __name__ == "__main__":
    main()
