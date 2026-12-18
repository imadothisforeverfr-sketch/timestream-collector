"""Writes the OCR word-list fixtures: what Windows OCR returns for an end-of-match scoreboard,
as {"t": text, "x", "y", "w", "h"} boxes in pixels. Synthetic: made-up player names, no player IDs,
no file paths. Run:  python tests/fixtures/make_fixtures.py"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent
ME = "FixtureMe"


def words(width=1920, height=1080, *, result="VICTORY", mode="QUICK MATCH", map_line="YGGSGARD: YGGDRASILL PATH",
          me_row=("Hela", "18/4/9", "24,512", "3,210", "0"), me_name=ME, with_markers=True, with_header=True,
          replay="105764114413", duration="12:41", only_banner=False):
    sx, sy = width / 1920, height / 1080
    out = []

    def add(t, x, y, w, h=22):
        out.append({"t": t, "x": round(x * sx, 1), "y": round(y * sy, 1), "w": round(w * sx, 1), "h": round(h * sy, 1)})

    if result:
        add(result, 120, 40, 260, 60)
    if only_banner:
        return {"width": width, "height": height, "words": out}
    add(mode, 420, 52, 150)
    for i, part in enumerate(map_line.split()):
        add(part, 600 + i * 150, 52, 140)
    if duration:
        add("DURATION", 1500, 52, 110); add(duration, 1620, 52, 60)
    if with_markers:
        add("MEDALS", 1700, 150, 90); add("FINAL", 1180, 190, 70); add("HITS", 1255, 190, 55)
    if with_header:
        add("K/D/A", 760, 190, 70); add("DAMAGE", 900, 190, 90)
        add("HEALING", 1020, 190, 100); add("DAMAGE", 1350, 190, 90); add("BLOCKED", 1445, 190, 100)
    names = [(me_name, me_row)] + [(f"Teammate{i}", ("", f"{i}/{i+2}/{i+1}", f"{9000 + i * 811:,}", f"{i * 1200:,}", f"{i * 900:,}")) for i in range(1, 6)]
    names += [(f"Rival{i}", ("", f"{i+3}/{i}/{i}", f"{12000 + i * 733:,}", f"{i * 700:,}", f"{i * 1500:,}")) for i in range(1, 7)]
    y = 240
    for n, (name, (hero, kda, dmg, heal, blk)) in enumerate(names):
        if n == 6:
            y += 60   # gap between the two teams
        if name:
            add(name, 300, y, 140)
        if hero:
            add(hero, 470, y, 90)
        add(kda, 760, y, 80); add(dmg, 905, y, 80); add(heal, 1030, y, 70)
        add(str(3 + n % 4), 1200, y, 30)       # final hits
        add(blk, 1460, y, 70)
        y += 52
    if replay:
        add("REPLAY", 300, y + 30, 80); add("ID:", 385, y + 30, 30); add(replay, 420, y + 30, 150)
    return {"width": width, "height": height, "words": out}


FIXTURES = {
    "scoreboard_qp_1080p": words(),
    "scoreboard_18v18": words(mode="18 VS 18", result="DEFEAT", replay="", map_line="KLYNTAR: CELESTIAL HUSK"),
    "scoreboard_competitive_no_header": words(mode="COMPETITIVE", with_header=False, result=""),
    "scoreboard_ocr_slips": words(me_row=("Hela", "l8/4/9", "24.5K", "3,2l0", "O")),
    "scoreboard_no_hero_text": words(me_row=("", "7/7/7", "11,000", "0", "15,400")),
    "scoreboard_me_missing": words(me_name="SomebodyElse"),
    "banner_only": words(only_banner=True),
    "not_scoreboard": words(with_markers=False),
}

if __name__ == "__main__":
    for name, data in FIXTURES.items():
        (HERE / f"{name}.json").write_text(json.dumps(data, indent=0), encoding="utf-8")
    print(f"wrote {len(FIXTURES)} fixtures")
