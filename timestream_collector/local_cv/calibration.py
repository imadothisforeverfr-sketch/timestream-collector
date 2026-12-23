"""Calibration intake and dry run for local_cv's in-match reading (contract 2.0.2). Nothing here writes to the inbox.

Layout (calibration\\ next to collector.py, git-ignored except README.md; collector.json "local_cv.live.calibration_dir"
moves it):

    calibration\\profiles\\<width>x<height>@<scale>\\     one per screen setup, e.g. 1920x1080@100, 2560x1440@125
        mid_match_ref.png                  lossless screenshot of the game window mid-match (sets regions + colours)
        calibration.json                   regions, colours, thresholds, what the reference shows, check result
        portraits\\<hero name>.png          kill-feed portrait crops, e.g. hela.png, hela.enemy.png, "black panther.ally.png"
        checks\\<any>.png + <any>.expect.json  frames calibration has NOT seen, with what they show (the fixture check)
        checks\\clips.json                 more check frames taken from your own video clips (mp4) in memory, never
                                            saved: [{"clip": "E:\\...\\x.mp4", "at": 65, "expect": {...}},
                                                    {"clip": ..., "from": 60, "to": 80, "step": 1, "expect": {"kills": 1}}]

- `--calibrate`: measures the reference, fills in colours / thresholds from what calibration.json "marks" say the
  picture shows, writes crops of each region to out\\calibration\\<profile>\\ to look at, writes the kill-feed
  portraits of rows with you from clips.json frames to out\\calibration\\<profile>\\portraits\\ (portrait pixels
  only, no names: rename the ones you recognise to <hero name>.png and move them into portraits\\), and clears "check".
- Lossy sources (webp screenshots, video clips) are fine for checks: colour tolerances and the portrait difference
  scale are set wide enough for compression. The reference should still be a PNG of the game window.
- `--calibration-check`: runs the reader on every checks\\*.png, compares with its .expect.json, writes a dry-run
  match file per frame to out\\dryrun\\<profile>\\ (source.name "collector-selftest-calibration", validated, never
  sent), and records "check": {"passed": true ...} only when every frame matches. Live events stay off until then.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from statistics import median

from .. import __version__, contract
from ..config import ROOT
from . import live, pngio
from .parse import NAMES, Word, find_hero, hero_by_id

REF = "mid_match_ref.png"
CAL = "calibration.json"
DATA = ROOT / "timestream_collector" / "data"      # what comes with the tool: hero pictures, one measured layout
KEY_RE = re.compile(r"^(\d{3,5})x(\d{3,5})@(\d{2,3})$")
DRYRUN_NAME = "collector-selftest-calibration"   # "selftest": Timestream never saves it, even if it reached an inbox
ARROW_TOL_XY = 0.05


class CalibrationError(RuntimeError):
    pass


def profile_key(width: int, height: int, scale: int | None) -> str:
    return f"{int(width)}x{int(height)}@{int(scale or 100)}"


def root(live_cfg: dict | None = None) -> Path:
    d = (live_cfg or {}).get("calibration_dir")
    return Path(d) if d else ROOT / "calibration"


def live_root(live_cfg: dict | None = None) -> Path:
    """Where live reading takes its layout from: your own calibration, else the one that comes with the tool."""
    mine = root(live_cfg)
    if (live_cfg or {}).get("calibration_dir") or any((mine / "profiles").glob(f"*/{CAL}")):
        return mine
    return DATA / "calibration"


REGION_KEYS = ("killfeed_roi", "ult_box", "ult_ring", "minimap_roi")
COLOUR_KEYS = ("arrow_rgb", "arrow_tol", "ult_ready_rgb", "ult_ready_tol", "ult_lit_min")
THRESHOLD_KEYS = ("ult_box_ready", "ult_box_used", "ult_ready_fill", "ult_used_fill", "highlight_min", "feed_same_text",
                  "portrait_min_conf", "portrait_min_margin", "portrait_other_floor", "name_match")


def template(key: str) -> dict:
    d = live.DEFAULTS
    return {
        "_about": "One screen setup. --calibrate fills 'measured' and the colours; --calibration-check fills 'check'.",
        "profile": key,
        "regions": {k: d[k] for k in REGION_KEYS},
        "colours": {k: d[k] for k in COLOUR_KEYS},
        "thresholds": {k: d[k] for k in THRESHOLD_KEYS},
        # what mid_match_ref.png shows: fill these in so --calibrate can take colours from the right places
        "marks": {"arrow_at": None, "ult_state": None},
        "level_xp": None,
        "measured": None,
        "check": {"passed": False},
    }


def resolve_key(base: Path, width: int, height: int, scale: int | None) -> tuple[str, str]:
    """(profile key, note) for a game window: the exact <w>x<h>@<scale> profile, else the only profile of that
    window size (regions are fractions of the window, so the display scale rarely matters)."""
    key = profile_key(width, height, scale)
    if (base / "profiles" / key).is_dir():
        return key, ""
    same = sorted(p.name for p in (base / "profiles").glob(f"{int(width)}x{int(height)}@*") if p.is_dir()) \
        if (base / "profiles").is_dir() else []
    if len(same) == 1:
        return same[0], f"no {key} profile: using {same[0]} (same window size)"
    return key, ""


def _inside(path: Path, parent: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(parent))
        return True
    except ValueError:
        return False


def safe_out(out: Path | None) -> Path:
    """The out folder for crops and dry-run files: never Timestream's inbox or anything inside it."""
    from ..inbox import default_inbox
    o = Path(out) if out else ROOT / "out"
    if _inside(o, default_inbox()) or _inside(default_inbox(), o):
        raise CalibrationError(f"{o} is (or holds) Timestream's inbox: calibration never writes there; pick another --out")
    return o


class Profile:
    def __init__(self, base: Path, key: str):
        if not KEY_RE.match(key):
            raise CalibrationError(f'profile "{key}" isn\'t <width>x<height>@<scale>, e.g. 1920x1080@100')
        self.key, self.dir = key, base / "profiles" / key
        self.width, self.height, self.scale = (int(x) for x in KEY_RE.match(key).groups())

    @property
    def cal_path(self) -> Path:
        return self.dir / CAL

    def load(self) -> dict:
        if not self.cal_path.exists():
            return template(self.key)
        try:
            data = json.loads(self.cal_path.read_text(encoding="utf-8-sig"))
        except ValueError as ex:
            raise CalibrationError(f"{self.cal_path.name} isn't valid JSON: {ex}") from None
        t = template(self.key)
        for k in ("regions", "colours", "thresholds", "marks"):
            t[k].update({x: v for x, v in (data.get(k) or {}).items() if x in t[k] or k == "marks"})
        for k in ("level_xp", "measured", "check"):
            if k in data:
                t[k] = data[k]
        return t

    def save(self, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cal_path.with_name(CAL + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.cal_path)

    def settings(self, data: dict | None = None) -> dict:
        """live.DEFAULTS overridden by this profile's regions, colours and thresholds."""
        d = data or self.load()
        s = {**live.DEFAULTS, **d["regions"], **d["colours"], **d["thresholds"]}
        if d.get("level_xp"):
            s["level_xp"] = d["level_xp"]
        return s

    def passed(self) -> bool:
        return bool((self.load().get("check") or {}).get("passed"))

    def portraits(self, s: dict | None = None) -> tuple[live.PortraitMatcher, list[str]]:
        """Templates from portraits\\<hero name>[.ally|.enemy|.<anything>].png. Returns (matcher, problems)."""
        s = s or self.settings()
        pm = live.PortraitMatcher(size=s["portrait_size"], other_floor=s["portrait_other_floor"],
                                  min_conf=s["portrait_min_conf"], min_margin=s["portrait_min_margin"])
        bad = []
        d = self.dir / "portraits"
        for f in sorted(d.glob("*.png")) if d.is_dir() else []:
            name = f.name[:-4].split(".")[0]
            h = hero_by_id(name) or _hero_exact(name)
            if not h:
                bad.append(f"{f.name}: no hero named \"{name}\" in game_names.json")
                continue
            fr = pngio.read(f)
            pm.add(h["id"], fr, (0, 0, fr.width, fr.height))
        return pm, bad

    def clip_checks(self) -> list[dict]:
        p = self.dir / "checks" / "clips.json"
        if not p.exists():
            return []
        try:
            items = json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as ex:
            raise CalibrationError(f"checks\\clips.json isn't valid JSON: {ex}") from None
        if not isinstance(items, list):
            raise CalibrationError("checks\\clips.json must be a list of {clip, at | from/to/step, expect}")
        return items

    def same_shape(self, fr) -> bool:
        """The profile's own size, or the same aspect ratio (a clip recorded smaller): regions are fractions."""
        return (fr.width, fr.height) == (self.width, self.height) or \
            abs(fr.width / fr.height - self.width / self.height) <= 0.01 * self.width / self.height

    def ref_frame(self):
        p = self.dir / REF
        if not p.exists():
            raise CalibrationError(f"no {REF} in {self.dir}: save a lossless (PNG) screenshot of the game window mid-match there")
        fr = pngio.read(p)
        if (fr.width, fr.height) != (self.width, self.height):
            raise CalibrationError(f"{REF} is {fr.width}x{fr.height} but the profile is {self.key}: "
                                   "use a picture of the game window only, at the size the game runs at")
        return fr, hashlib.sha1(p.read_bytes()).hexdigest()


def _hero_exact(name: str) -> dict | None:
    n = re.sub(r"[^a-z0-9]", "", name.lower())
    return next((h for h in NAMES["heroes"] if re.sub(r"[^a-z0-9]", "", h["name"].lower()) == n), None)


def _words(ocr, frame) -> list[Word]:
    if ocr is None:
        return []
    return [w if isinstance(w, Word) else Word.of(w) for w in ocr.read(frame.bgra, frame.width, frame.height)]


def _in(box, w: Word) -> bool:
    return box[0] <= w.cx <= box[2] and box[1] <= w.cy <= box[3]


def _ring_brightness(frame, ring) -> list[int]:
    cx, cy, r = ring[0] * frame.width, ring[1] * frame.height, ring[2] * frame.height
    import math
    return sorted(max(live._rgb_at(frame, int(cx + r * math.cos(a)), int(cy + r * math.sin(a))))
                  for a in (2 * math.pi * i / 48 for i in range(48)))


def _outline(frame, boxes) -> "live.Frame":
    """A copy of the frame with each region outlined (magenta) to look at."""
    from .capture import Frame
    buf = bytearray(frame.bgra)
    for x0, y0, x1, y1 in boxes:
        for x in range(max(0, x0), min(frame.width, x1)):
            for y in (y0, y1 - 1):
                if 0 <= y < frame.height:
                    buf[(y * frame.width + x) * 4:(y * frame.width + x) * 4 + 3] = b"\xff\x00\xff"
        for y in range(max(0, y0), min(frame.height, y1)):
            for x in (x0, x1 - 1):
                if 0 <= x < frame.width:
                    buf[(y * frame.width + x) * 4:(y * frame.width + x) * 4 + 3] = b"\xff\x00\xff"
    return Frame(bytes(buf), frame.width, frame.height)


def feed_words(ocr, frame, s: dict) -> list[Word]:
    """OCR of the kill-feed area only (enlarged 2x on small frames), the way live capture reads it."""
    if ocr is None:
        return []
    box = live.roi_box(s["killfeed_roi"], frame.width, frame.height)
    if hasattr(ocr, "read_box"):
        return ocr.read_box(frame, box, 2 if frame.height < s["feed_upscale_below"] else 1)
    return [w for w in _words(ocr, frame) if _in(box, w)]


def _ult_box_px(frame, s: dict) -> tuple[int, int, int, int]:
    if s.get("ult_box"):
        return live.roi_box(s["ult_box"], frame.width, frame.height)
    ult = s["ult_ring"]
    k = ult[2] * frame.height * 1.6
    return (int(ult[0] * frame.width - k), int(ult[1] * frame.height - k), int(ult[0] * frame.width + k), int(ult[1] * frame.height + k))


def _clip_frames(item: dict) -> tuple[str, list[float], list]:
    from . import capture
    clip = Path(item["clip"])
    if "at" in item:
        times = [float(item["at"])]
    else:
        f, t, st = float(item["from"]), float(item["to"]), float(item.get("step", 1))
        times = [round(f + i * st, 3) for i in range(int((t - f) / st) + 1)]
    if not clip.exists():
        raise CalibrationError(f"clip {clip} not found")
    label = f"{clip.stem}@{times[0]:g}s" + (f"-{times[-1]:g}s" if len(times) > 1 else "")
    return label, times, capture.clip_frames(clip, times)


def calibrate(base: Path, key: str, ocr=None, my_name: str = "", out: Path | None = None) -> dict:
    """Measure mid_match_ref.png and update calibration.json. Returns a report. Clears the check result."""
    prof = Profile(base, key)
    o = safe_out(out) / "calibration" / key
    data = prof.load()
    fr, sha = prof.ref_frame()
    s = prof.settings(data)
    marks, report, notes = data["marks"], {"profile": key}, []

    # minimap arrow (only on HUDs with a minimap): its colour from where marks.arrow_at says it is
    if s.get("minimap_roi"):
        if marks.get("arrow_at"):
            ax, ay = marks["arrow_at"]
            px = [live._rgb_at(fr, int(ax * fr.width) + dx, int(ay * fr.height) + dy) for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2)]
            data["colours"]["arrow_rgb"] = [int(median(p[c] for p in px)) for c in range(3)]
            s["arrow_rgb"] = data["colours"]["arrow_rgb"]
            if not _inside_box(ax, ay, s["minimap_roi"]):
                notes.append("marks.arrow_at is outside regions.minimap_roi: move the region")
        else:
            notes.append("marks.arrow_at not set: arrow colour left as it was ([x, y] of your arrow, 0..1 of the picture)")
        report["arrow"] = live.arrow_pos(fr, s["minimap_roi"], s["arrow_rgb"], s["arrow_tol"])
    else:
        report["arrow"] = None
        notes.append("regions.minimap_roi is null: this HUD has no minimap, so events carry no position")

    # ult: the % box (or a ring on older HUDs)
    state = marks.get("ult_state")
    if s.get("ult_box"):
        if state == "ready":
            px = [p for p in live._grid(fr, live.roi_box(s["ult_box"], fr.width, fr.height), 24, 16)
                  if p[0] > p[2] + 80 and p[1] > p[2] + 40]
            if len(px) >= 20:
                data["colours"]["ult_ready_rgb"] = [int(median(p[c] for p in px)) for c in range(3)]
                s["ult_ready_rgb"] = data["colours"]["ult_ready_rgb"]
            else:
                notes.append('marks.ult_state is "ready" but the ult box holds almost no yellow: check regions.ult_box')
        elif state != "empty":
            notes.append('marks.ult_state not set ("ready" or "empty"): ult colour left as it was')
        level, ready_at, _u = live.ult_level(fr, s)
        if state == "empty" and level >= ready_at:
            notes.append(f"marks.ult_state is \"empty\" but the ult box reads {level:.2f} (ready at {ready_at}): check regions.ult_box")
        report["ult"] = {"box_ready_share": round(level, 2), "ready_at": ready_at}
    else:
        br = _ring_brightness(fr, s["ult_ring"])
        if state == "ready":
            data["colours"]["ult_lit_min"] = max(60, int(br[len(br) // 10] * 0.85))
        elif state == "empty":
            data["colours"]["ult_lit_min"] = min(250, max(s["ult_lit_min"], br[-1] + 25))
        else:
            notes.append('marks.ult_state not set ("ready" or "empty"): ring brightness threshold left as it was')
        s["ult_lit_min"] = data["colours"]["ult_lit_min"]
        report["ult"] = {"fill": round(live.ult_fill(fr, s["ult_ring"], s["ult_lit_min"]), 2),
                         "brightness_min_median_max": [br[0], br[len(br) // 2], br[-1]]}

    # kill feed on the reference (often empty: that's fine)
    kf = live.roi_box(s["killfeed_roi"], fr.width, fr.height)
    pm, bad = prof.portraits(s)
    rows = live.read_feed(feed_words(ocr, fr, s), my_name, fr, portraits=pm, cfg=s) if ocr else []
    if ocr is None:
        notes.append("Windows OCR not available: kill-feed rows not measured")
    report["killfeed"] = [{"mine": r.mine, "side": r.side, "hero": r.other_hero, "highlighted": r.highlighted} for r in rows]
    report["portraits"] = {"heroes": sorted(hero_by_id(h)["name"] for h in pm.templates), "problems": bad}

    # crops to look at (out\ is git-ignored and stays on this PC; the reference holds no other player's name)
    ub = _ult_box_px(fr, s)
    boxes = [kf, ub]
    pngio.write(o / "killfeed.png", fr, kf)
    pngio.write(o / "ult.png", fr, ub)
    if s.get("minimap_roi"):
        mm = live.roi_box(s["minimap_roi"], fr.width, fr.height)
        pngio.write(o / "minimap.png", fr, mm)
        boxes.append(mm)
    pngio.write(o / "regions.png", _outline(fr, boxes))
    report["crops"] = str(o)

    # portraits of the rows with you in clips.json frames: pixels of the portrait only, never a name
    crops = []
    for item in prof.clip_checks():
        try:
            label, times, frames = _clip_frames(item)
        except (CalibrationError, RuntimeError, OSError) as ex:
            notes.append(f"clip skipped: {ex}")
            continue
        for t, cf in zip(times, frames):
            for i, r in enumerate(live.read_feed(feed_words(ocr, cf, s), my_name, cf, cfg=s) if ocr else []):
                if not (r.mine and r.portraits):
                    continue
                for who in ("other", "you"):
                    p = o / "portraits" / f"{Path(item['clip']).stem}_{t:g}s_row{i + 1}_{r.mine}_{who}.png"
                    pngio.write(p, cf, r.portraits[who])
                    crops.append(p.name)
    report["portrait_crops"] = crops

    data["measured"] = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "ref_sha1": sha,
                        "version": __version__, **{k: report[k] for k in ("arrow", "ult")}, "killfeed_rows": len(rows)}
    data["check"] = {"passed": False, "why": "calibration changed: run --calibration-check"}
    prof.save(data)
    report["notes"] = notes
    return report


def _inside_box(x, y, roi) -> bool:
    return roi[0] <= x <= roi[2] and roi[1] <= y <= roi[3]


def _hero_id(v) -> str | None:
    if v in (None, ""):
        return None
    h = hero_by_id(str(v)) or _hero_exact(str(v)) or find_hero(str(v))
    if not h:
        raise CalibrationError(f'expect file names a hero "{v}" that isn\'t in game_names.json')
    return h["id"]


def _eval_frame(fr, exp: dict, s: dict, pm, ocr, my_name: str) -> dict:
    """What the reader sees in one frame, compared with what the expect block says."""
    r = {"fails": []}
    rows_all = live.read_feed(feed_words(ocr, fr, s), my_name, fr, portraits=pm, cfg=s)
    rows = [x for x in rows_all if x.mine]
    got_kf = [{"mine": x.mine, "hero": x.other_hero, "side": x.side, "heroConf": x.hero_conf} for x in rows]
    r["killfeed"], r["sides"] = got_kf, [x.side for x in rows_all]
    if "killfeed" in exp:
        want = exp["killfeed"] or []
        if len(want) != len(rows):
            r["fails"].append(f"kill feed: {len(rows)} row(s) with you, expected {len(want)}")
        for i, (w, g) in enumerate(zip(want, got_kf)):
            if w.get("mine") != g["mine"]:
                r["fails"].append(f"kill feed row {i + 1}: {g['mine']}, expected {w.get('mine')}")
            if "hero" in w and _hero_id(w["hero"]) != g["hero"]:
                r["fails"].append(f"kill feed row {i + 1}: hero {g['hero']} (confidence {g['heroConf']}), expected {_hero_id(w['hero'])}")
            if w.get("side") and w["side"] != g["side"]:
                r["fails"].append(f"kill feed row {i + 1}: side read as {g['side']}, expected {w['side']}")
    if "sides" in exp and exp["sides"] != r["sides"]:
        r["fails"].append(f"kill feed sides (every row, top first) read as {r['sides']}, expected {exp['sides']}")
    level, ready_at, _u = live.ult_level(fr, s)
    r["ult_level"] = round(level, 2)
    if "ult" in exp and (level >= ready_at) != (exp["ult"] == "ready"):
        r["fails"].append(f"ult reads {level:.2f} (ready at {ready_at}): {'ready' if level >= ready_at else 'not ready'}, expected {exp['ult']}")
    pos = live.arrow_pos(fr, s["minimap_roi"], s["arrow_rgb"], s["arrow_tol"])
    r["arrow"] = pos
    if "arrow" in exp:
        want = exp["arrow"]
        if want is None and pos is not None:
            r["fails"].append(f"arrow found at {pos['x']}, {pos['y']}; expected none")
        elif want is not None and (pos is None or abs(pos["x"] - want[0]) > ARROW_TOL_XY or abs(pos["y"] - want[1]) > ARROW_TOL_XY):
            r["fails"].append(f"arrow at {pos and (pos['x'], pos['y'])}, expected {want} (within {ARROW_TOL_XY})")
    r["_rows"], r["_pos"], r["_ult_ready"] = rows, pos, level >= ready_at
    if "proficiency" in exp:
        prows = live.parse_proficiency(_words(ocr, fr), s.get("level_xp"))
        w = exp["proficiency"]
        g = prows[0] if prows else {}
        r["_prof"] = prows
        if g.get("heroId") != _hero_id(w.get("hero")) or ("level" in w and g.get("level") != w["level"]) or ("points" in w and g.get("points") != w["points"]):
            r["fails"].append(f"proficiency read as {g or 'nothing'}, expected {w}")
    return r


def _eval_sequence(frames: list, times: list[float], exp: dict, s: dict, pm, ocr, my_name: str) -> dict:
    """Frames of a stretch of clip through the live tracker: the events it would send, counted."""
    tr = live.LiveTracker(my_name, s, pm)
    for t, fr in zip(times, frames):
        tr.feed(t, fr, feed_words(ocr, fr, s))
    ev = tr.events()
    got = {"kills": sum(e["type"] == "kill" for e in ev), "deaths": sum(e["type"] == "death" for e in ev),
           "ult_ready": sum(e["type"] == "ult" and e["data"]["state"] == "ready" for e in ev),
           "fights": sum(e["type"] == "fight" for e in ev)}
    r = {"fails": [], "events": got, "_events": ev}
    for k, v in exp.items():
        if k in got and got[k] != v:
            r["fails"].append(f"{k}: {got[k]} over {times[0]:g}-{times[-1]:g} s, expected {v}")
    return r


def _dry_run(o: Path, key: str, name: str, events: list, prows: list) -> str:
    doc = contract.build(source_name=DRYRUN_NAME, source_version=__version__, source_kind="other", method="sample",
                         ended_at=datetime.now().astimezone(), mode="Quick Play", result="win",
                         hero_ids=[prows[0]["heroId"] if prows else "1036"], events=events or None, proficiency=prows or None)
    doc["source"]["calibration"] = {"profile": key, "frame": name, "dryRun": True}
    contract.validate(doc)
    o.mkdir(parents=True, exist_ok=True)
    p = o / (re.sub(r"[^A-Za-z0-9_.@-]+", "_", name) + ".dryrun.json")
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(contract.dumps(doc), encoding="utf-8")
    tmp.replace(p)
    return str(p)


def check(base: Path, key: str, ocr=None, my_name: str = "", out: Path | None = None) -> dict:
    """Run the reader on every unseen frame (checks\\*.png, and checks\\clips.json frames read from your clips in
    memory) and compare with what each expect block says.

    .expect.json / clips.json "expect" for one frame (every part optional):
      {"killfeed": [{"mine": "kill" | "death", "hero": "Hela" | null, "side": "ally" | "enemy"}],   rows with you, top first
       "sides": ["ally", "enemy", null],   whose team got each kill, every row top first (null = not readable)
       "ult": "ready" | "not_ready", "arrow": [x, y] | null, "proficiency": {"hero": "Hela", "level": 12, "points": 340}}
    clips.json "expect" for a stretch (from / to / step): {"kills": 1, "deaths": 0, "ult_ready": 0, "fights": 2}
    """
    prof = Profile(base, key)
    o = safe_out(out) / "dryrun" / key
    data = prof.load()
    s = prof.settings(data)
    pm, bad = prof.portraits(s)
    ref_sha = None
    if (prof.dir / REF).exists():
        ref_sha = hashlib.sha1((prof.dir / REF).read_bytes()).hexdigest()
    pngs = sorted((prof.dir / "checks").glob("*.png")) if (prof.dir / "checks").is_dir() else []
    clips = prof.clip_checks()
    results, problems = [], [*bad]
    if not pngs and not clips:
        problems.append(f"no frames in {prof.dir / 'checks'}: add at least one mid-match PNG calibration hasn't seen, "
                        "with a .expect.json, or clips.json entries")
    if ocr is None:
        problems.append("Windows OCR isn't available: the kill feed can't be read")
    if not my_name:
        problems.append("note: local_cv.my_name isn't set; rows with you are found by the game's highlight only")
    for f in pngs:
        exp_p = f.with_name(f.name[:-4] + ".expect.json")
        if hashlib.sha1(f.read_bytes()).hexdigest() == ref_sha:
            results.append({"frame": f.name, "fails": ["this is mid_match_ref.png: the check needs a frame calibration hasn't seen"]})
            continue
        if not exp_p.exists():
            results.append({"frame": f.name, "fails": [f"no {exp_p.name}"]})
            continue
        fr = pngio.read(f)
        r = _eval_frame(fr, json.loads(exp_p.read_text(encoding="utf-8-sig")), s, pm, ocr, my_name)
        r["frame"] = f.name
        if not prof.same_shape(fr):
            r["fails"].append(f"frame is {fr.width}x{fr.height}, profile is {key} (another shape)")
        results.append(r)
    for item in clips:
        try:
            label, times, frames = _clip_frames(item)
        except (CalibrationError, RuntimeError, OSError, KeyError, ValueError) as ex:
            results.append({"frame": str(item.get("clip")), "fails": [f"clip entry unreadable: {ex}"]})
            continue
        exp = item.get("expect") or {}
        if len(frames) == 1:
            r = _eval_frame(frames[0], exp, s, pm, ocr, my_name)
        else:
            r = _eval_sequence(frames, times, exp, s, pm, ocr, my_name)
        r["frame"] = label
        if not all(prof.same_shape(x) for x in frames):
            r["fails"].append(f"clip frames are {frames[0].width}x{frames[0].height}: another shape than {key}")
        results.append(r)
    # the dry run: the match file these detections would ride in, checked by the contract, never sent
    for r in results:
        if "_events" in r:
            events = [e for e in r.pop("_events")]
            for e in events:
                if e["type"] in ("kill", "death"):
                    e.setdefault("hint", {"src": "live_cv"})
            prows = []
        elif "_rows" in r:
            events = []
            for i, x in enumerate(r.pop("_rows")):
                e = contract.kill_event(10 + i, x.other_hero, r["_pos"]) if x.mine == "kill" else contract.death_event(10 + i, x.other_hero, None, r["_pos"])
                e["hint"] = {"src": "live_cv", "heroConf": x.hero_conf}
                events.append(e)
            if r.pop("_ult_ready"):
                events.append({"at": 20, "type": "ult", "data": {"state": "ready"}})
            r.pop("_pos", None)
            prows = r.pop("_prof", [])
        else:
            continue
        try:
            r["dryrun"] = _dry_run(o, key, r["frame"], events, prows)
        except contract.ContractError as ex:
            r["fails"].append(f"dry-run file fails the contract: {ex}")
    hard = [p for p in problems if not p.startswith("note:")]
    ok_all = bool(results) and not hard and all(not r["fails"] for r in results)
    data["check"] = {"passed": ok_all, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                     "frames": len(results), "version": __version__,
                     "ref_sha1": (data.get("measured") or {}).get("ref_sha1")}
    if not ok_all:
        data["check"]["why"] = "; ".join(hard + [f"{r['frame']}: {x}" for r in results for x in r["fails"]])[:600]
    prof.save(data)
    return {"profile": key, "passed": ok_all, "frames": results, "problems": problems, "out": str(o)}


def rescale(box: list, frm: tuple[int, int], to: tuple[int, int]) -> list:
    """A region measured on one window size, for another. The HUD is drawn in units of the smaller of width / 1920 and
    height / 1080 and hangs on the edges of the window: here the right one, and the top or the bottom, whichever is nearer."""
    (w0, h0), (w1, h1) = frm, to
    s = min(w1 / 1920, h1 / 1080) / min(w0 / 1920, h0 / 1080)
    kx, ky = w0 * s / w1, h0 * s / h1
    x = lambda v: 1 - (1 - v) * kx
    y = (lambda v: v * ky) if box[1] + box[3] < 1 else (lambda v: 1 - (1 - v) * ky)
    return [round(min(1.0, max(0.0, f(v))), 4) for f, v in ((x, box[0]), (y, box[1]), (x, box[2]), (y, box[3]))]


def scaled_settings(base: Path, width: int, height: int) -> tuple[dict | None, live.PortraitMatcher | None, str]:
    """(settings, portraits, the profile used) for a window size nobody measured, from a profile that passed its check.
    Only for HUDs with the ult % box and without a minimap; those are the ones whose places are known on every size."""
    d = base / "profiles"
    for p in sorted(d.iterdir()) if d.is_dir() else []:
        if not KEY_RE.match(p.name):
            continue
        s, pm, _why = live_settings(base, p.name)
        if s is None or not s["ult_box"] or s["minimap_roi"]:
            continue
        prof = Profile(base, p.name)
        for k in ("killfeed_roi", "ult_box"):
            s[k] = rescale(s[k], (prof.width, prof.height), (width, height))
        return s, pm, p.name
    return None, None, ""


def live_settings(base: Path, key: str) -> tuple[dict | None, live.PortraitMatcher | None, str]:
    """(settings, portraits, why) for live capture on this screen. settings None = stay off, with why."""
    try:
        prof = Profile(base, key)
    except CalibrationError as ex:
        return None, None, str(ex)
    if not prof.cal_path.exists():
        return None, None, f"no calibration for {key} (calibration\\profiles\\{key}\\{CAL})"
    data = prof.load()
    if not (data.get("check") or {}).get("passed"):
        return None, None, f"calibration {key} hasn't passed --calibration-check"
    s = prof.settings(data)
    pm, _bad = prof.portraits(s)
    return s, pm, ""
