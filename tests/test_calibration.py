"""Calibration intake and dry run for in-match reading: profile layout, --calibrate, --calibration-check, the
live gate, the inbox guard, and the post-match file staying safe. Synthetic pictures only; standard library only."""
from __future__ import annotations

import io
import json
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from test_live import ALLY, ENEMY, Canvas, C as LEGACY  # noqa: E402
from timestream_collector import compat, contract  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.cli import main, run_adapters  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.local_cv import calibration as cal, track  # noqa: E402
from timestream_collector.local_cv import live, pngio  # noqa: E402
from timestream_collector.local_cv.capture import Frame  # noqa: E402

ME = "FixtureMe"
W, H = 960, 540
KEY = f"{W}x{H}@100"
HERO_A, HERO_B = ("Hela", "1024"), ("Black Panther", "1026")
ARROW = list(live.DEFAULTS["arrow_rgb"])
# these synthetic frames use the older HUD layout (ult ring, minimap); the user's own profile is checked on real frames
REGIONS = {k: LEGACY[k] for k in cal.REGION_KEYS}
PORTRAIT = {"A": ((30, 200, 40), (20, 40, 210)), "B": ((230, 120, 20), (150, 30, 160))}
ROW_H = 10


def word(t, x, y, w, h=ROW_H):
    return {"t": t, "x": x, "y": y, "w": w, "h": h}


def row(left, right, y):
    return [word(left, 730, y, 70), word(right, 860, y, 70)]


def pbox(y, at="right"):
    """The other player's portrait in a row from row(): right of the victim's name (your kill), left of the killer's."""
    return live.portrait_box((730, y, 930, y + ROW_H), at, ROW_H)


def paint_portrait(cv, y, kind, at):
    x0, y0, x1, y1 = pbox(y, at)
    a, b = PORTRAIT[kind]   # two colours side by side: a hero's portrait, as far as a colour histogram goes
    cv.box(x0, y0, (x0 + x1) / 2, y1, a)
    cv.box((x0 + x1) / 2, y0, x1, y1, b)


def scene(tag, rows, arrow=(0.3, 0.4), ult=True, ally=ALLY, enemy=ENEMY):
    """A mid-match frame: kill-feed rows [(left, right, y, side, portrait kind)], your arrow, the ult ring."""
    cv = Canvas(W, H, tag)
    words = []
    for left, right, y, side, kind in rows:
        cv.box(730 - ROW_H * 2, y - 3, 935, y + ROW_H + 3, ally if side == "ally" else enemy)
        if kind:   # the OTHER player's portrait: left of the right name for your kill, of the left name for your death
            paint_portrait(cv, y, kind, "left" if right == ME else "right")
        words += row(left, right, y)
    cv.ult(ult)
    if arrow:
        cv.arrow(*arrow)
    cv.buf[0] = tag   # the fake OCR's key (pixel 0's blue byte survives the PNG round trip)
    return cv.frame(), words


class FakeOcr:
    def __init__(self):
        self.by_tag = {}

    def read(self, bgra, width, height):
        return self.by_tag.get(bgra[0], [])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.base, self.out, self.inbox = t / "calibration", t / "out", t / "fake-inbox"
        self.inbox.mkdir()
        self.p = mock.patch("timestream_collector.inbox.default_inbox", return_value=self.inbox)
        self.p.start()
        self.ocr = FakeOcr()
        self.prof = cal.Profile(self.base, KEY)

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def put(self, name, frame, words):
        self.ocr.by_tag[frame.bgra[0]] = words
        pngio.write(name, frame)

    def setup_profile(self, marks=True):
        """A reference, two portraits cut from it, and calibration marks: what a user would do by hand."""
        d = cal.template(KEY)
        d["regions"] = dict(REGIONS)
        self.prof.save(d)
        ref, words = scene(1, [(ME, "Rival1", 40, "ally", "A"), ("Rival2", ME, 60, "enemy", "B")], arrow=(0.06, 0.1))
        self.put(self.prof.dir / cal.REF, ref, words)
        pngio.write(self.prof.dir / "portraits" / "hela.png", ref, pbox(40, "right"))
        pngio.write(self.prof.dir / "portraits" / "black panther.enemy.png", ref, pbox(60, "left"))
        if marks:
            d = self.prof.load()
            mx0, my0, mx1, my1 = LEGACY["minimap_roi"]
            d["marks"] = {"arrow_at": [mx0 + 0.06 * (mx1 - mx0), my0 + 0.1 * (my1 - my0)], "ult_state": "ready"}
            self.prof.save(d)

    def add_check(self, name, rows, expect, **kw):
        self.n = getattr(self, "n", 9) + 1
        fr, words = scene(self.n, rows, **kw)
        self.put(self.prof.dir / "checks" / f"{name}.png", fr, words)
        (self.prof.dir / "checks" / f"{name}.expect.json").write_text(json.dumps(expect), encoding="utf-8")


class Layout(Base):
    def test_resolve_key_falls_back_to_the_only_profile_of_that_size(self):
        self.prof.save(cal.template(KEY))
        self.assertEqual(cal.resolve_key(self.base, W, H, 100), (KEY, ""))
        key, note = cal.resolve_key(self.base, W, H, 125)
        self.assertEqual(key, KEY)
        self.assertIn("same window size", note)
        self.assertEqual(cal.resolve_key(self.base, 1280, 720, 100)[0], "1280x720@100")

    def test_profile_keys(self):
        self.assertEqual(cal.profile_key(2560, 1440, 125), "2560x1440@125")
        self.assertEqual(cal.profile_key(1920, 1080, None), "1920x1080@100")
        with self.assertRaises(cal.CalibrationError):
            cal.Profile(self.base, "1920x1080")

    def test_reference_size_must_match_the_profile(self):
        self.prof.save(cal.template(KEY))
        pngio.write(self.prof.dir / cal.REF, Canvas(800, 600).frame())
        with self.assertRaisesRegex(cal.CalibrationError, "800x600"):
            cal.calibrate(self.base, KEY, self.ocr, ME, self.out)

    def test_never_writes_to_the_inbox(self):
        with self.assertRaisesRegex(cal.CalibrationError, "inbox"):
            cal.safe_out(self.inbox)
        with self.assertRaisesRegex(cal.CalibrationError, "inbox"):
            cal.safe_out(self.inbox / "sub")
        with self.assertRaisesRegex(cal.CalibrationError, "inbox"):
            cal.safe_out(self.inbox.parent)       # a folder that holds the inbox

    def test_portrait_names_and_variants(self):
        self.setup_profile()
        pngio.write(self.prof.dir / "portraits" / "hela.ally.png", Canvas(17, 19).frame())
        pngio.write(self.prof.dir / "portraits" / "nobody.png", Canvas(17, 19).frame())
        pm, bad = self.prof.portraits()
        self.assertEqual(sorted(pm.templates), [HERO_A[1], HERO_B[1]])
        self.assertEqual(len(pm.templates[HERO_A[1]]), 2)   # hela.png + hela.ally.png
        self.assertEqual(len(bad), 1)
        self.assertIn("nobody", bad[0])


class Calibrate(Base):
    def test_measures_colours_and_writes_crops(self):
        self.setup_profile()
        rep = cal.calibrate(self.base, KEY, self.ocr, ME, self.out)
        d = self.prof.load()
        self.assertEqual(d["colours"]["arrow_rgb"], ARROW)
        self.assertGreater(d["colours"]["ult_lit_min"], 100)
        self.assertEqual(rep["ult"]["fill"], 1.0)
        self.assertEqual([(r["mine"], r["hero"]) for r in rep["killfeed"]], [("kill", HERO_A[1]), ("death", HERO_B[1])])
        self.assertAlmostEqual(rep["arrow"]["x"], 0.06, delta=0.03)
        for f in ("killfeed.png", "minimap.png", "ult.png", "regions.png"):
            self.assertTrue((self.out / "calibration" / KEY / f).exists(), f)
        self.assertFalse(d["check"]["passed"])
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_unset_marks_are_reported_not_guessed(self):
        self.setup_profile(marks=False)
        before = self.prof.load()["colours"]
        rep = cal.calibrate(self.base, KEY, self.ocr, ME, self.out)
        self.assertEqual(self.prof.load()["colours"], before)
        self.assertEqual(len([n for n in rep["notes"] if "marks." in n]), 2)

    def test_without_ocr_still_measures_pixels(self):
        self.setup_profile()
        rep = cal.calibrate(self.base, KEY, None, ME, self.out)
        self.assertEqual(rep["killfeed"], [])
        self.assertTrue(any("OCR" in n for n in rep["notes"]))


class Check(Base):
    def ready(self):
        self.setup_profile()
        cal.calibrate(self.base, KEY, self.ocr, ME, self.out)

    def test_unseen_frame_passes_and_dry_run_stays_out_of_the_inbox(self):
        self.ready()
        self.add_check("fight1", [("Rival3", "Rival4", 30, "enemy", None), (ME, "Rival5", 50, "ally", "B"), ("Rival6", ME, 70, "enemy", "A")],
                       {"killfeed": [{"mine": "kill", "hero": "Black Panther", "side": "ally"}, {"mine": "death", "hero": "Hela"}],
                        "ult": "ready", "arrow": [0.7, 0.6]}, arrow=(0.7, 0.6))
        self.add_check("quiet", [], {"killfeed": [], "ult": "not_ready", "arrow": None}, arrow=None, ult=False)
        rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertTrue(rep["passed"], rep)
        self.assertTrue(self.prof.passed())
        self.assertEqual(list(self.inbox.iterdir()), [])
        files = sorted((self.out / "dryrun" / KEY).glob("*.dryrun.json"))
        self.assertEqual(len(files), 2)
        for f in files:
            d = json.loads(f.read_text(encoding="utf-8"))
            contract.validate(d)
            self.assertIn("selftest", d["source"]["name"])
            self.assertTrue(d["source"]["calibration"]["dryRun"])
            self.assertNotIn(ME, f.read_text(encoding="utf-8"))
            self.assertNotIn("Rival", f.read_text(encoding="utf-8"))
        d = json.loads(files[0].read_text(encoding="utf-8"))
        kills = [e for e in d["events"] if e["type"] in ("kill", "death")]
        self.assertEqual([(e["type"], e["data"].get("victimHeroId") or e["data"].get("killerHeroId")) for e in kills],
                         [("kill", HERO_B[1]), ("death", HERO_A[1])])
        self.assertEqual(kills[0]["hint"]["src"], "live_cv")
        s, pm, why = cal.live_settings(self.base, KEY)
        self.assertIsNotNone(s, why)

    def test_a_wrong_expectation_fails_and_keeps_live_off(self):
        self.ready()
        self.add_check("f", [(ME, "Rival5", 50, "ally", "B")], {"killfeed": [{"mine": "kill", "hero": "Hela"}]})
        rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertFalse(rep["passed"])
        self.assertIn("hero", rep["frames"][0]["fails"][0])
        s, _pm, why = cal.live_settings(self.base, KEY)
        self.assertIsNone(s)
        self.assertIn("hasn't passed", why)

    def test_unknown_portrait_is_null_not_a_guess(self):
        self.ready()
        self.add_check("f", [(ME, "Rival5", 50, "ally", None)], {"killfeed": [{"mine": "kill", "hero": None}]})
        rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertTrue(rep["passed"], rep)
        self.assertIsNone(rep["frames"][0]["killfeed"][0]["hero"])

    def test_the_reference_is_not_an_unseen_frame(self):
        self.ready()
        (self.prof.dir / "checks").mkdir(exist_ok=True)
        shutil.copy(self.prof.dir / cal.REF, self.prof.dir / "checks" / "ref.png")
        (self.prof.dir / "checks" / "ref.expect.json").write_text("{}", encoding="utf-8")
        rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertFalse(rep["passed"])
        self.assertIn("hasn't seen", rep["frames"][0]["fails"][0])

    def test_no_frames_fails_and_no_name_is_a_note(self):
        self.ready()
        self.assertFalse(cal.check(self.base, KEY, self.ocr, ME, self.out)["passed"])
        self.add_check("f", [], {})
        rep = cal.check(self.base, KEY, self.ocr, "", self.out)   # the game's highlight finds rows with you
        self.assertTrue(rep["passed"], rep)
        self.assertTrue(any("my_name" in p for p in rep["problems"]))
        self.assertTrue(cal.check(self.base, KEY, self.ocr, ME, self.out)["passed"])

    def clip(self, entries, frames):
        clip = Path(self.tmp.name) / "clip.mp4"
        clip.write_bytes(b"")
        (self.prof.dir / "checks").mkdir(exist_ok=True)
        (self.prof.dir / "checks" / "clips.json").write_text(json.dumps([{"clip": str(clip), **e} for e in entries]),
                                                             encoding="utf-8")
        return mock.patch("timestream_collector.local_cv.capture.clip_frames", side_effect=lambda p, ts: [frames[t] for t in ts])

    def test_clip_frames_and_stretches(self):
        self.ready()
        quiet, _w = scene(20, [], arrow=None, ult=False)
        kill, words = scene(21, [(ME, "Rival5", 50, "ally", "B")], arrow=None, ult=False)
        self.ocr.by_tag[21] = words
        frames = {0.0: quiet, 1.0: kill, 2.0: kill, 3.0: kill, 4.0: quiet}
        with self.clip([{"at": 1, "expect": {"killfeed": [{"mine": "kill", "hero": "Black Panther"}], "sides": ["ally"]}},
                        {"from": 0, "to": 4, "step": 1, "expect": {"kills": 1, "deaths": 0, "ult_ready": 0}}], frames):
            rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertTrue(rep["passed"], rep)
        self.assertEqual(rep["frames"][-1]["events"]["kills"], 1)
        self.assertTrue(all(Path(r["dryrun"]).exists() for r in rep["frames"]))
        with self.clip([{"from": 0, "to": 4, "step": 1, "expect": {"kills": 2}}], frames):
            rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertFalse(rep["passed"])
        self.assertIn("kills: 1", rep["frames"][0]["fails"][0])

    def test_missing_clip_fails(self):
        self.ready()
        (self.prof.dir / "checks").mkdir(exist_ok=True)
        (self.prof.dir / "checks" / "clips.json").write_text(json.dumps([{"clip": "Z:/nope.mp4", "at": 1}]), encoding="utf-8")
        rep = cal.check(self.base, KEY, self.ocr, ME, self.out)
        self.assertFalse(rep["passed"])
        self.assertIn("not found", rep["frames"][0]["fails"][0])

    def test_frames_of_the_same_shape_count(self):
        self.ready()
        self.assertTrue(self.prof.same_shape(Canvas(W * 2, H * 2).frame()))   # a clip recorded smaller / larger
        self.assertFalse(self.prof.same_shape(Canvas(W, W).frame()))

    def test_recalibrating_clears_the_pass(self):
        self.ready()
        self.add_check("f", [], {})
        self.assertTrue(cal.check(self.base, KEY, self.ocr, ME, self.out)["passed"])
        cal.calibrate(self.base, KEY, self.ocr, ME, self.out)
        self.assertFalse(self.prof.passed())

    def test_cli(self):
        self.ready()
        self.add_check("f", [(ME, "Rival5", 50, "ally", "B")], {"killfeed": [{"mine": "kill", "hero": "Black Panther"}]})
        cfgp = Path(self.tmp.name) / "c.json"
        cfgp.write_text(json.dumps({"local_cv": {"my_name": ME, "live": {"calibration_dir": str(self.base)}}}), encoding="utf-8")
        with mock.patch("timestream_collector.local_cv.ocr.WinOcr", return_value=self.ocr):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--calibration-check", "--profile", KEY, "--config", str(cfgp), "--out", str(self.out)])
            self.assertEqual(code, 0, err.getvalue())
            self.assertTrue(json.loads(out.getvalue())["passed"])
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = main(["--calibration-check", "--profile", KEY, "--config", str(cfgp), "--out", str(self.inbox)])
            self.assertEqual(code, 1)
            self.assertIn("inbox", err.getvalue())
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):   # a new profile: folders made
                main(["--calibrate", "--profile", "1280x720@150", "--config", str(cfgp), "--out", str(self.out)])
        self.assertTrue((self.base / "profiles" / "1280x720@150" / "calibration.json").exists())
        self.assertTrue((self.base / "profiles" / "1280x720@150" / "portraits").is_dir())
        self.assertEqual(list(self.inbox.iterdir()), [])


class LiveGate(Base):
    def adapter(self, frames, **live_cfg):
        cfg = {"local_cv": {"my_name": ME, "clear_frames": 2, "cooldown_sec": 3,
                            "live": {"enabled": True, "calibration_dir": str(self.base), **live_cfg}}}
        clock = iter(range(100, 300, 2))
        return LocalCV(cfg, state_dir=Path(self.tmp.name) / "state", frames=iter(frames), ocr=self.ocr, clock=lambda: next(clock))

    def test_no_passed_check_keeps_live_off(self):
        self.setup_profile()
        a = self.adapter([scene(5, [])[0]])
        with redirect_stderr(io.StringIO()) as err:
            list(a.poll())
        self.assertIsNone(a.tracker)
        self.assertIn("hasn't passed", err.getvalue())
        self.assertIn("stay off", err.getvalue())

    def test_passed_check_turns_it_on_for_that_screen_only(self):
        self.setup_profile()
        cal.calibrate(self.base, KEY, self.ocr, ME, self.out)
        self.add_check("f", [], {})
        self.assertTrue(cal.check(self.base, KEY, self.ocr, ME, self.out)["passed"])
        a = self.adapter([scene(5, [])[0]])
        list(a.poll())
        self.assertIsNotNone(a.tracker)
        self.assertEqual(a.live_profile, KEY)
        self.assertEqual(a.tracker.c["arrow_rgb"], ARROW)
        other = self.adapter([Frame(bytes(1280 * 720 * 4), 1280, 720)])   # this profile has a minimap: not for other sizes
        with redirect_stderr(io.StringIO()) as err:
            list(other.poll())
        self.assertIsNone(other.tracker)
        self.assertIn("1280x720@100", err.getvalue())

    HUD = {"killfeed_roi": [0.76, 0.02, 0.995, 0.175], "ult_box": [0.893, 0.875, 0.976, 0.965], "minimap_roi": None}

    def percent_hud(self, passed=True):
        """The current HUD, measured at 1680x1050."""
        d = self.base / "profiles" / "1680x1050@100"
        d.mkdir(parents=True)
        (d / "calibration.json").write_text(json.dumps({"regions": self.HUD, "check": {"passed": passed}}), encoding="utf-8")

    def run_sizes(self, *sizes):
        a = self.adapter([Frame(bytes(w * h * 4), w, h) for w, h in sizes])
        with redirect_stderr(io.StringIO()) as err:
            for _ in sizes:
                list(a.poll())
        return a, err.getvalue()

    def test_any_16_9_or_16_10_size_works_from_one_measured_size(self):
        self.percent_hud()
        for w, h in ((1920, 1080), (2560, 1440), (3840, 2160), (2560, 1600), (1366, 768)):
            a, said = self.run_sizes((w, h))
            self.assertIsNotNone(a.tracker, f"{w}x{h}: {said}")
            s = min(w / 1920, h / 1080)
            x0, y0, x1, y1 = a.tracker.c["ult_box"]     # the same distance from the bottom right corner, in HUD units
            for got, want in zip(((1 - x0) * w / s, (1 - y0) * h / s, (1 - x1) * w / s, (1 - y1) * h / s), (205.4, 150, 46.1, 42)):
                self.assertAlmostEqual(got, want, delta=0.5)
            y = a.tracker.c["killfeed_roi"]
            self.assertAlmostEqual(y[1] * h / s, 24, delta=0.5)
            self.assertAlmostEqual(y[3] * h / s, 210, delta=0.5)

    def test_unknown_shapes_and_unchecked_profiles_stay_off(self):
        self.percent_hud()
        a, said = self.run_sizes((3440, 1440))
        self.assertIsNone(a.tracker)
        self.assertEqual(said.count("stay off"), 1)
        self.percent_hud_unchecked()
        self.assertIsNone(self.run_sizes((2560, 1440))[0].tracker)

    def percent_hud_unchecked(self):
        p = self.base / "profiles" / "1680x1050@100" / "calibration.json"
        p.write_text(json.dumps({"regions": self.HUD, "check": {"passed": False}}), encoding="utf-8")

    def test_a_new_size_while_running_keeps_the_match(self):
        self.percent_hud()
        a, _ = self.run_sizes((1920, 1080), (2560, 1600))
        self.assertAlmostEqual((1 - a.tracker.c["ult_box"][1]) * 1600 / (2560 / 1920), 150, delta=0.5)
        self.assertEqual(a.tracker.start, 100)          # the same tracker, from the first frame on
        b, said = self.run_sizes((3440, 1440), (2560, 1440))
        self.assertIsNotNone(b.tracker, said)           # a size that can't be read doesn't switch it off for good

    def test_bad_live_events_never_cost_the_match(self):
        score = json.loads((Path(__file__).parent / "fixtures" / "scoreboard_qp_1080p.json").read_text(encoding="utf-8"))["words"]
        fr = Frame(bytes(1920 * 1080 * 4), 1920, 1080)
        self.ocr.by_tag[0] = score
        a = self.adapter([fr, fr], require_check=False)
        bad = [{"at": 5, "type": "kill", "data": {"victimHeroId": "1011", "byMe": True, "victimName": "Rival1"}}]
        box = Path(self.tmp.name) / "box"
        out = {"events": bad, "heroes": [], "timeline": None}
        with mock.patch.object(track.MatchTracker, "finish", return_value=out), redirect_stderr(io.StringIO()):
            sent = sum(run_adapters([a], box, compat.LEGACY, Ledger(Path(self.tmp.name) / "state")) for _ in range(2))
        self.assertEqual(sent, 1)
        (doc,) = [json.loads(p.read_text(encoding="utf-8")) for p in box.glob("*.json")]
        self.assertNotIn("events", doc)
        self.assertIn("victimName", doc["source"]["liveDropped"])
        self.assertFalse((Path(self.tmp.name) / "state" / "board_seen.json").exists() and "Rival1" in
                         (Path(self.tmp.name) / "state" / "board_seen.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["me"]["kills"], 18)   # the scoreboard's numbers, untouched


class Png(unittest.TestCase):
    def test_reads_filtered_rgba(self):
        """A PNG written with Sub / Up / Average / Paeth rows (as Snipping Tool does) reads back exactly."""
        w, h = 7, 5
        px = [[(x * 30 % 256, y * 50 % 256, (x * y * 11) % 256, 255) for x in range(w)] for y in range(h)]
        raw, prev = bytearray(), bytes(w * 4)
        for y in range(h):
            line = bytes(c for p in px[y] for c in p)
            f = y % 5
            out = bytearray()
            for i, v in enumerate(line):
                a = line[i - 4] if i >= 4 else 0
                b, c = prev[i], prev[i - 4] if i >= 4 else 0
                pred = (0, a, b, (a + b) // 2, pngio._paeth(a, b, c))[f]
                out.append((v - pred) & 255)
            raw += bytes([f]) + out
            prev = line

        def chunk(k, b):
            return struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b) & 0xFFFFFFFF)
        data = pngio.SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")
        fr = pngio.decode(data)
        for y in range(h):
            for x in range(w):
                i = (y * w + x) * 4
                self.assertEqual((fr.bgra[i + 2], fr.bgra[i + 1], fr.bgra[i]), px[y][x][:3])

    def test_round_trip_and_crop(self):
        cv = Canvas(40, 30)
        cv.box(10, 5, 20, 15, (200, 100, 50))
        fr = cv.frame()
        back = pngio.decode(pngio.encode(fr))
        self.assertEqual(back.bgra[0::4], fr.bgra[0::4])
        self.assertEqual(back.pixel(0.375, 0.33), (200, 100, 50))
        crop = pngio.decode(pngio.encode(fr, (10, 5, 20, 15)))
        self.assertEqual((crop.width, crop.height, crop.pixel(0.5, 0.5)), (10, 10, (200, 100, 50)))


class Margin(unittest.TestCase):
    def test_two_lookalike_heroes_give_no_hero(self):
        cv = Canvas(40, 40)
        cv.box(0, 0, 20, 40, (240, 240, 240))
        f = cv.frame()
        pm = live.PortraitMatcher()
        pm.add("1024", f, (0, 0, 40, 40))
        pm.add("1026", f, (0, 0, 40, 40))
        self.assertEqual(pm.match_conf(f, (0, 0, 40, 40)), (None, 1.0))
        pm2 = live.PortraitMatcher(templates={"1024": pm.templates["1024"][0]})
        self.assertEqual(pm2.match(f, (0, 0, 40, 40)), "1024")


if __name__ == "__main__":
    unittest.main()
