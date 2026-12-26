"""Your hero from the HUD: swaps, deaths and looks nobody has labelled; the match ID's map and mode; a scoreboard that
closes before it says who won. Synthetic pictures only."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_match_page as tm  # noqa: E402
from timestream_collector import auto, compat, contract  # noqa: E402
from timestream_collector.adapters import local_cv as lc  # noqa: E402
from timestream_collector.cli import run_adapters  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.local_cv import board as bd, digits, heroart as ha  # noqa: E402
from timestream_collector.local_cv.track import MatchTracker  # noqa: E402

A, B, C = tm.HEROES[0], tm.HEROES[1], tm.HEROES[3]


def hud(i: int, place, w: int = 1920, h: int = 1080) -> np.ndarray:
    """A frame with hero i's picture where the HUD draws it (bd.HUD_ME = yours, bd.HUD_OTHER = the player you watch)."""
    s = min(w / 1920, h / 1080)
    px = np.full((h, w, 3), 40, np.float32)
    r, y, x = place
    k = 2 * r * s
    art = digits.resize(tm.picture(i), ha.STRIP_W, ha.STRIP_H)[:, ha.FEED_IN_STRIP:ha.FEED_IN_STRIP + ha.FEED_W]
    big = digits.resize(art, int(round(ha.FEED_W * k)), int(round(ha.FEED_H * k)))
    x0, y0 = int(round(bd.HUD_BOX[0] * s + x * k)), int(round(h - bd.HUD_BOX[2] * s + y * k))
    px[y0:y0 + big.shape[0], x0:x0 + big.shape[1]] = big
    return px


class Hud(unittest.TestCase):
    def test_yours_somebody_elses_and_nothing(self):
        art = tm.art()
        for size in ((1920, 1080), (2560, 1440), (1680, 1050)):
            self.assertEqual(bd.read_hud(hud(2, bd.HUD_ME, *size), art)[:2], (1, tm.HEROES[2]), size)
            self.assertEqual(bd.read_hud(hud(2, bd.HUD_OTHER, *size), art)[:2], (-1, None), size)
        self.assertEqual(bd.read_hud(np.full((1080, 1920, 3), 40, np.float32), art)[0], 0)
        self.assertEqual(bd.read_hud(hud(30, bd.HUD_ME), art)[0], 0)          # nobody labelled that one
        self.assertEqual(bd.read_hud(hud(2, bd.HUD_ME), None)[0], 0)

    def test_the_picture_it_keeps_is_the_one_it_finds(self):
        art = tm.art()
        art.add("feed", "9999", bd.hud_look(hud(30, bd.HUD_ME)))
        self.assertEqual(bd.read_hud(hud(30, bd.HUD_ME), art)[:2], (1, "9999"))


class MatchId(unittest.TestCase):
    def test_map_and_mode(self):
        f = bd.from_match_id
        self.assertEqual(f("5513818_1798009598_1101216_11001_12"), ("Hall Of Djalia", "Quick Play"))
        self.assertEqual(f("5513818_1798009598_1267216_11001_12"), ("Hall Of Djalia", "Competitive"))
        for s in (None, "", "5513818_1798009598_9999216_11001_12", "5513818_1798009598_1101216_11002_12", "a_b"):
            self.assertEqual(f(s), (None, None), s)

    def test_length_when_it_was_never_shown(self):
        f = bd.length_from_id
        self.assertEqual(f("5513818_1798009598_1101216_11001_12", 1798010277), 584)      # the game said 578
        self.assertEqual(f("5517717_1798006425_1317351_11001_11", 1798007145, 1), 558)   # Domination, two rounds: the game said 554
        self.assertEqual(f("5517717_1798006425_1317351_11001_11", 1798007145, 2), 499)
        for mid, end in ((None, 1), ("5513818_1798009598_9999216_11001_12", 1798010277), ("5513818_1798009598_1101216_11001_12", 1798020277)):
            self.assertIsNone(f(mid, end))

    def test_breaks_between_rounds(self):
        f = bd.breaks_from_id
        for mid, end, dur, n in (("5517717_1798006425_1317351_11001_11", 1798007143, 554, 1), ("5513259_1798002699_1317239_11001_12", 1798003906, 986, 2),
                                 ("5513429_1798004204_1235344_11001_12", 1798004832, 465, 1), ("5513485_1798086208_1439153_11001_12", 1798087225, 776, 2),
                                 ("5513818_1798009598_1101216_11001_12", 1798010274, 578, 0), ("5517415_1798084580_1148978_11001_11", 1798085000, 300, 0),
                                 ("5513818_1798009598_1267216_11001_12", 1798010274, 578, None), (None, 1, 578, None)):
            self.assertEqual(f(mid, end, dur), n, mid)

    def test_no_number_twice_and_every_map_known(self):
        q, c = bd.NAMES["mapIds"]["Quick Play"], bd.NAMES["mapIds"]["Competitive"]
        self.assertFalse(set(q) & set(c))
        self.assertLessEqual(set(q.values()) | set(c.values()), set(bd.NAMES["maps"]))


class Swaps(unittest.TestCase):
    """The match starts at 1000 and lasts 600 s."""

    def tracker(self, seen, kills=()):
        """seen: (from, to, kind, hero), one reading every 2 s."""
        t = MatchTracker("", None, tm.art())
        t.start, t.last = 1000.0, 1600.0
        t.kf.kills = list(kills)
        for a, b, kind, hid in seen:
            for q in range(a, b, 2):
                t.note_hud(float(q), kind, hid)
        return t

    def finish(self, t, last=C, deaths=None):
        b = tm.full_board()
        b.rows[tm.OWN].hero_id = last
        if deaths is not None:
            b.rows[tm.OWN].stats["deaths"] = deaths
        self.board = b
        out = t.finish(1600, 600, b, last, "win", "Convoy")
        contract.check_timeline(out["timeline"])
        return out

    def test_longest_played_comes_first(self):
        t = self.tracker([(1000, 1260, 1, A), (1260, 1270, 0, None), (1270, 1500, 1, B), (1500, 1504, 1, tm.HEROES[4]), (1504, 1600, 1, C)])
        out = self.finish(t)
        self.assertEqual(out["heroes"], [A, B, C])                            # 4 s on another hero is a look, not a swap
        self.assertEqual(next(r["h"] for r in out["timeline"]["lob"] if r["me"]), [A, B, C])

    def test_a_killer_whose_name_was_cut_short(self):
        """OCR lost the first letters of the name, so the crop starts too far right: the picture sits more to the left."""
        from timestream_collector.local_cv import feed as fd
        for off in (0, 6, 11):
            k = tm.kill(1100, 2, 3)
            k.by_hero, k.by_conf = None, 0.0
            r = SimpleNamespace(by_art=np.roll(tm.crop(2), -off, axis=1), of_art=None)
            fd.KillFeed(tm.art())._heroes(k, r)
            self.assertEqual(k.by_hero, tm.HEROES[2], off)

    def test_seconds_on_each_hero(self):
        t = self.tracker([(1000, 1260, 1, A), (1260, 1270, 0, None), (1270, 1500, 1, B), (1500, 1504, 1, tm.HEROES[4]), (1504, 1600, 1, C)])
        sec = self.finish(t)["seconds"]
        self.assertEqual(list(sec), [A, B, C])
        for h, want in ((A, 260), (B, 230), (C, 96)):
            self.assertAlmostEqual(sec[h], want, delta=6)
        self.assertEqual(self.finish(self.tracker([]))["seconds"], {})                              # nothing watched: nothing said
        self.assertEqual(self.finish(self.tracker([(1000, 1100, 1, C), (1100, 1600, 0, None)]))["seconds"], {})      # mostly unknown

    def test_seconds_reach_the_file(self):
        from timestream_collector.local_cv.machine import Emission
        from timestream_collector.local_cv.parse import Reading
        r = Reading(is_scoreboard=True, note="", result="win", hero_id=A)
        doc = lc.LocalCV.to_doc(Emission(r, True, False, {"overall": 0.9}, 3), heroes=[A, B], seconds={A: 300, B: 120})
        contract.validate(doc)
        self.assertEqual(doc["me"]["heroSeconds"], {A: 300, B: 120})
        doc["me"]["heroSeconds"] = {"1099": 5}
        self.assertRaises(contract.ContractError, contract.validate, doc)

    def test_without_the_hud_the_scoreboard_says_it(self):
        self.assertEqual(self.finish(self.tracker([]))["heroes"], [C])

    def test_death_on_an_earlier_hero(self):
        """The kill feed shows the hero you were then, which the end scoreboard doesn't know."""
        k = tm.kill(1097, 7, 0)
        k.of_hero, k.row.of_text, k.row.of_art = A, "", tm.crop(20)
        t = self.tracker([(1000, 1100, 1, A), (1100, 1112, -1, None), (1112, 1200, 1, A), (1200, 1600, 1, C)], [k])
        b = [e for e in self.finish(t, deaths=1)["events"] if e["type"] == "death"]
        self.assertEqual([(e["at"], e["data"]["killerHeroId"]) for e in b], [(97.0, tm.HEROES[7])])

    def test_death_nobody_saw_in_the_kill_feed(self):
        seen = [(1000, 1100, 1, C), (1100, 1112, -1, None), (1112, 1300, 1, C), (1300, 1310, 0, None), (1310, 1600, 1, C)]
        out = self.finish(self.tracker(seen), deaths=3)
        d = [e for e in out["events"] if e["type"] == "death"]                # Tab or a menu (1300) is no death
        self.assertEqual([(round(e["at"]), e["data"]["killerHeroId"]) for e in d], [(96, None)])
        self.assertEqual(self.finish(self.tracker(seen), deaths=0)["events"], [])     # the scoreboard counts them

    def test_a_teammates_death_while_you_live_is_not_yours(self):
        k = tm.kill(1101, 7, tm.OWN)
        t = self.tracker([(1000, 1600, 1, C)], [k])
        self.assertEqual([e for e in self.finish(t, last=tm.HEROES[tm.OWN])["events"] if e["type"] == "death"], [])

    def look(self, t, i, a, b):
        for q in range(a, b, 2):
            t.note_hud(float(q), 1, t._new_look(hud(i, bd.HUD_ME)))

    def test_a_new_look_is_named_by_the_pick_screen(self):
        t = self.tracker([(1000, 1300, 1, A)])
        t.wrote(1303.0, B, False)                                             # hovered
        t.wrote(1305.0, C, False)                                             # the one the screen closed on
        self.look(t, 30, 1310, 1600)
        out = self.finish(t, last=None)
        self.assertEqual(out["heroes"], [A, C])
        self.assertEqual([(k, h) for k, h, _a in t.learned if k == "hud"], [("hud", C)])

    def test_a_new_look_is_named_by_tab_or_the_scoreboard(self):
        t = self.tracker([])
        self.look(t, 30, 1000, 1100)
        t.wrote(1100.0, B, True)
        self.look(t, 30, 1102, 1600)
        self.assertEqual((self.finish(t, last=None)["heroes"], t.hero_at(1050)), ([B], B))
        t = self.tracker([])
        self.look(t, 30, 1000, 1600)
        self.assertEqual(self.finish(t, last=C)["heroes"], [C])

    def test_the_hero_you_left_does_not_name_the_new_look(self):
        """Seen 2026-12-23: the pick screen's last read name was still the old hero's."""
        t = self.tracker([(1000, 1300, 1, A)])
        t.wrote(1303.0, A, False)
        self.look(t, 30, 1306, 1600)
        self.assertEqual(self.finish(t, last=C)["heroes"], [A, C])

    def test_watching_an_unlabelled_teammate_is_being_dead(self):
        t = self.tracker([(1000, 1100, 1, C), (1100, 1104, 0, None)])
        self.look(t, 30, 1104, 1110)
        for q in range(1112, 1600, 2):
            t.note_hud(float(q), 1, C)
        self.assertEqual([round(e["at"]) for e in self.finish(t, deaths=1)["events"] if e["type"] == "death"], [96])

    def test_a_look_nothing_names_says_nothing(self):
        t = self.tracker([])
        self.look(t, 30, 1000, 1400)
        self.look(t, 31, 1400, 1600)
        self.assertEqual(self.finish(t, last=C)["heroes"], [C])               # not known: most of the match, so no claim beyond the board
        self.assertFalse(any(str(h).startswith("?") for _t, _k, h in t.hud))


class ClosedEarly(unittest.TestCase):
    """Seen 2026-12-23: the scoreboard was up for three seconds, before DEFEAT; the match was lost."""

    def play(self, plan, words, info):
        brd, dark = tm.scoreboard(), np.full((1080, 1920, 3), 20, np.float32)
        head = [{"t": t, "x": x, "y": 225, "w": 90, "h": 20} for t, x in (("MEDALS", 980), ("FINAL", 1150), ("HITS", 1245))]
        pics = {0: tm.frame(dark, 0), 1: tm.frame(dark, 1), 2: tm.frame(brd, 2), 5: tm.frame(dark, 5)}
        now = [998.0]

        def clock():
            return now[0]

        with tempfile.TemporaryDirectory() as tmp:
            box, state = Path(tmp) / "inbox", Path(tmp) / "state"
            a = lc.LocalCV({"local_cv": {"my_name": "", "live": {"enabled": True, "require_check": False}}}, state_dir=state,
                           frames=iter([pics[p] for p in plan]), ocr=tm.Ocr({2: head + words, 1: [{"t": "DEFEAT", "x": 100, "y": 50, "w": 300, "h": 90}]}), clock=clock)
            a._art = tm.art()
            led, sent = Ledger(state), None
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(bd, "read_info", lambda f, o: dict(info) if f.bgra[0] in (1, 5) else {}):
                for _ in plan:
                    now[0] += 2
                    run_adapters([a], box, compat.LEGACY, led)
                    if sent is None and list(box.glob("*.json")):
                        sent = now[0]
            return [json.loads(p.read_text(encoding="utf-8")) for p in box.glob("*.json")], sent, list((state / "drafts").glob("*"))

    INFO = {"map": "Hall Of Djalia", "mapType": "Convergence", "durationSec": 578}

    def test_the_result_comes_after_it(self):
        docs, _at, drafts = self.play([0, 2, 2, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0], [], self.INFO)
        self.assertEqual((len(docs), drafts), (1, []))
        m = docs[0]["match"]
        self.assertEqual((m["result"], m["durationSec"], m["map"]), ("loss", 578, "Hall Of Djalia"))

    def test_svp_beside_your_team_is_a_loss(self):
        w = [{"t": "SVP", "x": 60, "y": 393, "w": 70, "h": 39}, {"t": "MVP", "x": 60, "y": 645, "w": 70, "h": 39}]
        docs, _at, _d = self.play([0, 2, 2, 0, 0, 0, 0, 0, 5, 5, 0], w, self.INFO)
        self.assertEqual([d["match"]["result"] for d in docs], ["loss"])
        f = SimpleNamespace(width=1920, height=1080)
        up, down = dict(w[0], t="MVP"), dict(w[1], t="SVP")
        self.assertEqual((lc.mvp_result(f, [up]), lc.mvp_result(f, [down]), lc.mvp_result(f, [up, w[1]])), ("win", "win", None))
        self.assertIsNone(lc.mvp_result(f, [dict(up, h=12), dict(up, x=700)]))         # chat, or a player called that

    def test_no_length_is_sent_without_waiting_for_ever(self):
        w = [{"t": "MVP", "x": 60, "y": 393, "w": 70, "h": 39}]
        docs, at, _d = self.play([0, 2, 2] + [0] * 40, w, {})
        self.assertEqual([(d["match"]["result"], d["match"]["durationSec"]) for d in docs], [("win", None)])
        self.assertLessEqual(at, 1000 + 60)

    def test_no_result_anywhere_is_still_a_draft(self):
        docs, _at, drafts = self.play([0, 2, 2] + [0] * 60, [], {})
        self.assertEqual((docs, len(drafts)), ([], 1))


class Ultrawide(unittest.TestCase):
    """3440x1440 and 5120x1440: read as a 16:9 picture, wherever the game keeps its HUD."""

    def wide(self, edge: bool, W: int = 3440, H: int = 1440) -> np.ndarray:
        w = H * 16 // 9
        a, m = hud(2, bd.HUD_ME, w, H), (W - w) // 2
        px = np.full((H, W, 3), 40, np.float32)
        px[:, m:m + w] = a if not edge else 40
        if edge:
            px[:, :w // 2] = a[:, :w // 2]
        return px

    def test_finds_the_hud_in_either_place(self):
        for W in (3440, 5120):
            for edge in (True, False):
                a = lc.LocalCV({}, state_dir=Path(tempfile.gettempdir()), frames=iter(()))
                a._art = tm.art()
                f = a._wide(tm.frame(self.wide(edge, W)))
                self.assertEqual((f.width, f.height, a._edge, a._edge_sure, f.raw.width), (2560, 1440, edge, True, W))
                self.assertEqual(bd.read_hud(bd.pixels(f), a.art)[:2], (1, tm.HEROES[2]))
                self.assertTrue(a._layout(f))

    def test_other_screens_are_left_alone(self):
        a = lc.LocalCV({}, state_dir=Path(tempfile.gettempdir()), frames=iter(()))
        f = tm.frame(np.full((1050, 1680, 3), 40, np.float32))
        self.assertIs(a._wide(f), f)

    def test_the_scoreboard_in_both_sizes(self):
        for s in (1440 / 1080, 3440 / 1920):
            i, r = bd.read_own(tm.frame(tm.scoreboard(3440, 1440, s)), tm.art())
            self.assertEqual((i, r.stats, r.hero_id), (tm.OWN, tm.STATS[tm.OWN], tm.HEROES[tm.OWN]))

    def test_corners_keep_clear_of_the_scoreboard(self):
        from timestream_collector.local_cv import capture
        top, bottom = 540 + bd.ROW_Y[0] - 24, 540 + bd.ROW_Y[-1] + 24
        self.assertTrue(all(h <= top if k.startswith("top") else 1080 - h >= bottom for k, (_w, h) in capture.CORNERS.items()))


class Log(unittest.TestCase):
    def test_the_last_ones_stay(self):
        with tempfile.TemporaryDirectory() as d:
            p, was = Path(d) / "auto.log", (sys.stdout, sys.stderr)
            for i in range(8):
                try:
                    auto.log_to(p)
                    print("run", i)
                    print("two\nlines")
                    sys.stdout.f.close()
                finally:
                    sys.stdout, sys.stderr = was
            self.assertEqual(sorted(x.name for x in Path(d).iterdir()), ["auto.1.log", "auto.2.log", "auto.3.log", "auto.4.log", "auto.5.log", "auto.log"])
            self.assertRegex((Path(d) / "auto.1.log").read_text(), r"^\d\d:\d\d:\d\d run 6\n\d\d:\d\d:\d\d two\n\d\d:\d\d:\d\d lines\n$")


if __name__ == "__main__":
    unittest.main()
