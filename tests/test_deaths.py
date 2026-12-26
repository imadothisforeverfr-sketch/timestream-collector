"""Your own rows on their white bar, the respawn countdown, and deaths from two looks at Tab."""
import contextlib
import io
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from timestream_collector import compat, contract
from timestream_collector.adapters.local_cv import LocalCV
from timestream_collector.ledger import Ledger
from timestream_collector.local_cv import board as bd, digits
from timestream_collector.local_cv import feed as fd
from timestream_collector.local_cv.parse import Reading
from timestream_collector.local_cv.track import MatchTracker
from timestream_collector.router import Router

RED, PURPLE, WHITE = (40, 40, 190), (200, 60, 110), (225, 225, 225)     # BGR


def bar(px, k, bg, left, right, s=1.0):
    """A kill feed row in slot k: names as blocks of colour on a bar."""
    W, y = px.shape[1], fd.SLOT_Y + fd.SLOT_DY * k
    f = lambda x0, x1, a, b, c: px.__setitem__((slice(int((y + a) * s), int((y + b) * s)), slice(int(W - x0 * s), int(W - x1 * s))), c)   # noqa: E731
    f(420, 60, -12, 12, bg)
    for x in range(380, 320, -10):
        f(x, x - 5, -5, 5, left)
    for x in range(190, 100, -10):
        f(x, x - 5, -5, 5, right)


def countdown(px, d, s=1.0, x=30, y=36):
    """The digit d in the countdown's place and colour."""
    a = digits.shapes()["clock"][d]
    k = s / bd.RESPAWN_K
    a = digits.resize(np.dstack([a] * 3), int(digits.CW * k), int(digits.CH * k))
    x0, y0 = int(bd.RESPAWN_BOX[0] * s + (x - digits.CW / 2) * k), int(bd.RESPAWN_BOX[1] * s + (y - digits.CH / 2) * k)
    px[y0:y0 + a.shape[0], x0:x0 + a.shape[1]] = (a * np.array([0, 146, 184])).astype(np.uint8)


class WhiteBars(unittest.TestCase):
    def test_your_kill_and_your_death_without_any_words(self):
        for s in (1.0, 2 / 3, 4 / 3):
            px = np.full((int(1080 * s), int(1920 * s), 3), 30, np.uint8)
            bar(px, 0, WHITE, PURPLE, RED, s)
            bar(px, 2, WHITE, RED, PURPLE, s)
            W = px.shape[1]
            self.assertEqual([fd.own_bar(px, fd.SLOT_Y + fd.SLOT_DY * k, W, s) for k in range(4)], ["kill", None, "death", None], s)
            self.assertTrue(fd.busy(px))

    def test_a_white_scene_or_a_plain_row_is_not_yours(self):
        px = np.full((1080, 1920, 3), 235, np.uint8)
        self.assertIsNone(fd.own_bar(px, fd.SLOT_Y, 1920, 1.0))
        px[:] = 30
        self.assertFalse(fd.busy(px))
        bar(px, 0, (30, 30, 60), PURPLE, RED)
        self.assertIsNone(fd.own_bar(px, fd.SLOT_Y, 1920, 1.0))

    def test_one_glimpse_of_an_unread_row_is_not_a_kill(self):
        kf = fd.KillFeed()
        art = np.random.default_rng(1).integers(0, 255, (fd.CROP_H, fd.CROP_W, 3)).astype(np.float32)
        row = lambda: fd.Row(48, "ally", "enemy", None, art, "", "", "kill", True)   # noqa: E731
        kf.feed(10.0, [row()])
        self.assertEqual(kf.settle(None), [])
        kf.feed(10.6, [row()])
        self.assertEqual(len(kf.settle(None)), 1)


class Respawn(unittest.TestCase):
    def test_countdown(self):
        for s in (1.0, 2 / 3, 4 / 3):
            for d in (1, 2, 5, 9):
                px = np.full((int(1080 * s), int(1920 * s), 3), 30, np.uint8)
                self.assertFalse(bd.respawning(px))
                countdown(px, d, s)
                self.assertTrue(bd.respawning(px), (s, d))

    def test_gold_elsewhere_is_no_countdown(self):
        px = np.full((1080, 1920, 3), 30, np.uint8)
        px[20:120, 20:150] = (0, 146, 184)
        self.assertFalse(bd.respawning(px))
        px[:] = 30
        countdown(px, 1, x=60)
        self.assertFalse(bd.respawning(px))


def label(px, name, s=1.0, dx=0):
    """The word next to the countdown, in the game's yellow."""
    with np.load(Path(bd.__file__).parents[1] / "data" / "views.npz") as z:
        m = z[name].astype(np.float32) / 255
    m = digits.resize(np.dstack([m] * 3), int(m.shape[1] * s), int(m.shape[0] * s))
    y, x = int(68 * s), int((165 + dx) * s)
    part = px[y:y + m.shape[0], x:x + m.shape[1], :3]
    part[:] = part * (1 - m) + np.array((20, 190, 230)) * m


class WhoseView(unittest.TestCase):
    """After your death the game shows it again from the other side, then your teammates."""

    def test_the_word_is_read(self):
        for s in (1.0, 2 / 3, 4 / 3):
            for name in ("replay", "watching"):
                px = np.full((int(1080 * s), int(1920 * s), 4), 40, np.uint8)
                self.assertIsNone(bd.view(px))
                label(px, name, s, dx=10)
                self.assertEqual(bd.view(px), name, s)

    def test_yellow_scenery_is_no_word(self):
        px = np.full((1080, 1920, 3), 40, np.uint8)
        px[60:130, 150:260] = (20, 190, 230)
        self.assertIsNone(bd.view(px))
        px[60:130, 150:350] = np.random.default_rng(2).choice([40, 200], (70, 200, 1)) * np.array((.1, .95, 1))
        self.assertIsNone(bd.view(px))

    def test_what_counts_in_each_view(self):
        real = lambda: fd.Row(48, "ally", "enemy", None, None, "OWNER", "VICTIM", "kill")   # noqa: E731
        theirs = lambda: fd.Row(48, "ally", "enemy", None, None, "KILLER", "MATE", "kill")   # noqa: E731
        now = {}
        with mock.patch.object(bd, "view", lambda px: now["view"]), mock.patch.object(fd, "rows", lambda *a, **k: [now["row"]()]):
            for view, row, n, mine in ((None, real, 1, "kill"), ("replay", theirs, 1, "kill"), ("watching", theirs, 2, None)):
                if view in (None, "replay"):
                    tr = MatchTracker() if view is None else tr   # noqa: F821
                now.update(view=view, row=row)
                tr.feed_only(10.0 + n, None, [])
                self.assertEqual((len(tr.kf.kills), tr.kf.kills[-1].row.mine), (n, mine), view)

    def test_a_swapped_row_without_the_word(self):
        kf = fd.KillFeed()
        kf.feed(10.0, [fd.Row(48, "ally", "enemy", None, None, "OWNER", "VICTIM", "kill")])
        kf.feed(18.0, [fd.Row(48, "enemy", "ally", None, None, "OWNER", "VICT1M", None)])
        self.assertEqual(len(kf.kills), 1)
        kf.feed(19.0, [fd.Row(48, "enemy", "ally", None, None, "VICTIM", "OWNER", None)])     # they got you back: real
        self.assertEqual(len(kf.kills), 2)


def board(deaths, own=0):
    b = bd.Board([bd.Row(0 if i < 6 else 1, me=i == own, stats={"kills": 20 + i, "deaths": d, "assists": i}) for i, d in enumerate(deaths)], own)
    return b


def tab(tr, t, final, deaths, order, own=0):
    """A look at Tab at t: `deaths` so far per end-scoreboard row, shown in another order."""
    rows = [bd.Row(0 if n < 6 else 1, stats={"kills": final.rows[i].stats["kills"], "deaths": deaths[i], "assists": final.rows[i].stats["assists"]}) for n, i in enumerate(order)]
    tr.note_tab(t, bd.Board(rows, order.index(own)))


ORDER = [3, 0, 1, 5, 4, 2, 8, 7, 6, 11, 9, 10]


class TabDeaths(unittest.TestCase):
    def setUp(self):
        self.tr = MatchTracker()
        self.tr.start, self.tr.last = 0.0, 600.0
        self.final = board([2, 1, 0, 0, 0, 0, 3, 0, 0, 0, 0, 0])
        self.zero = [0] * 12

    def kill(self, t, row, team):
        return (fd.Kill(t, t, fd.Row(0, "ally" if team == "enemy" else "enemy", team, None, None)), -1, row, None)

    def looks(self):
        a = list(self.zero)
        tab(self.tr, 100.0, self.final, a, ORDER)
        a[1], a[6] = 1, 1
        tab(self.tr, 110.0, self.final, a, ORDER)
        a[6] = 3
        tab(self.tr, 300.0, self.final, a, ORDER)

    def run_(self, kills=()):
        return sorted((round(k.t), b, w) for k, _a, b, w in self.tr._tab_deaths(list(kills), self.final, 0, 0.0, 600.0))

    def test_rows_are_found_in_another_order(self):
        self.looks()
        got = self.tr._tab_rows([], self.final, 600.0)
        self.assertTrue(all(ORDER[n] == j for n, j in got.items()))
        self.assertEqual(got[1], 0)          # yours

    def test_near_looks_place_a_death_far_ones_do_not(self):
        self.looks()
        self.assertEqual(self.run_(), [(105, 1, None), (105, 6, None)])      # row 6's other two: 190 s apart, no guess

    def test_a_death_the_feed_showed_is_not_added(self):
        self.looks()
        self.assertEqual(self.run_([self.kill(104.0, 1, "ally"), self.kill(107.0, 6, "enemy")]), [(104, 1, None), (107, 6, None)])

    def test_an_unnamed_victim_gets_their_row(self):
        self.looks()
        self.assertEqual(self.run_([self.kill(103.0, -1, "ally")]), [(103, 1, None), (105, 6, None)])

    def test_your_own_death_is_placed_by_the_hud(self):
        self.looks()
        for t in range(300, 361, 2):
            self.tr.hud.append((float(t), 0 if 330 <= t < 342 else 1, None))
        a = [1, 1, 0, 0, 0, 0, 3, 0, 0, 0, 0, 0]
        tab(self.tr, 360.0, self.final, a, ORDER)
        self.assertIn((328, 0, "death"), self.run_())

    def test_a_misread_look_adds_nothing(self):
        a = list(self.zero)
        tab(self.tr, 100.0, self.final, a, ORDER)
        a[6] = 3
        tab(self.tr, 105.0, self.final, a, ORDER)
        a[6] = 1
        tab(self.tr, 110.0, self.final, a, ORDER)
        self.assertEqual([x for x in self.run_() if x[1] == 6], [])

    def test_no_looks_no_change(self):
        self.assertEqual(self.run_([self.kill(5.0, 1, "ally")]), [(5, 1, None)])


class Countdown(unittest.TestCase):
    def test_the_countdown_makes_it_a_death_whoever_is_on_screen(self):
        tr = MatchTracker(art=SimpleNamespace(heroes={"1046"}))
        fr = SimpleNamespace(width=1920, height=1080, bgra=bytes(1920 * 1080 * 4))
        dead = lambda px: 12 <= self.t < 22   # noqa: E731
        with mock.patch.object(bd, "read_hud", lambda px, art: (1, "1046", 0.8)), mock.patch.object(bd, "respawning", dead), \
                mock.patch.object(bd, "read_ult", lambda f: 40), mock.patch.object(fd, "rows", lambda px, ws, art=None: []):
            for self.t in range(0, 41, 2):
                tr.feed(float(self.t), fr, [])
        self.assertEqual(tr._spells(lambda t: True), [(10.0, 12.0, 22.0)])
        out = tr._deaths([], 0, 3, lambda t: True)
        self.assertEqual([(round(k.t), w) for k, _a, _b, w in out], [(11, "death")])


    def test_golden_scenery_for_one_look_is_no_death(self):
        tr = MatchTracker()
        tr.hud = [(0.0, 1, "1046"), (2.0, 1, "1046"), (4.0, -1, None), (6.0, 1, "1046"), (8.0, 1, "1046")]
        tr.down = [4.0]
        self.assertEqual(tr._spells(lambda t: True), [])
        tr.down = [4.0, 6.0]
        tr.hud[3] = (6.0, -1, None)
        self.assertEqual(len(tr._spells(lambda t: True)), 1)


class OwnNumbers(unittest.TestCase):
    def test_agreement_decides(self):
        def read(*got):
            with mock.patch.object(digits, "read", side_effect=list(got)), mock.patch.multiple(digits, ink=mock.DEFAULT, ink_local=mock.DEFAULT, ink_gold=mock.DEFAULT):
                return digits.read_gold(None, 44)
        self.assertEqual(read((7, .9), (7, .8), (7, .7)), (7, .9))
        self.assertEqual(read((7, .9), (None, .2), (None, .1)), (7, .9))
        self.assertEqual(read((7, .9), (1, .8), (7, .7)), (7, .6))          # one of three says otherwise: less sure
        self.assertIsNone(read((7, .8), (1, .8), (None, .1))[0])
        self.assertIsNone(read((None, .1), (None, .2), (None, .3))[0])

    def test_frames_that_disagree_make_a_number_less_sure(self):
        def one(d):
            return bd.Board([bd.Row(0 if i < 6 else 1, stats={"deaths": d} if i == 0 else {}, conf={"deaths": .9} if i == 0 else {}) for i in range(12)], 0)
        self.assertEqual(bd.merge([one(5), one(5)]).me.conf["deaths"], .9)
        m = bd.merge([one(5), one(5), one(5), one(8)]).me
        self.assertEqual((m.stats["deaths"], m.conf["deaths"]), (5, .68))


class ReplayCode(unittest.TestCase):
    """A scoreboard opened from the history, for a match that was sent without its code."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state, self.box = Path(self.tmp.name) / "state", Path(self.tmp.name) / "inbox"
        self.a = LocalCV({"local_cv": {}}, state_dir=self.state, frames=iter([]), ocr=SimpleNamespace())
        self.doc = lambda end, k, mid: contract.build(   # noqa: E731
            source_name="timestream-collector", source_kind="screen-capture", method="ocr", ended_at=datetime.fromtimestamp(end).astimezone(), mode="Quick Play",
            result="win", hero_ids=["1036"], match={"matchId": mid, "durationSec": 600, "map": "Krakoa"}, me={"kills": k, "deaths": 4, "assists": 2})
        led = Ledger(self.state)
        led.add(self.doc(1798000000, 20, "5517723_1797999300_2042100_11001_11"), now=time.time())
        led.add(self.doc(1798003600, 25, None), now=time.time())

    def reading(self, k, code="105764114413", dur=600):
        r = Reading(is_scoreboard=True, result="win", duration_sec=dur, stats={"kills": k, "deaths": 4, "assists": 2})
        r.replay_id = code
        return r

    def look(self, *a, **k):
        return self.a._replay_code(SimpleNamespace(width=100, height=100), self.reading(*a, **k))

    def test_two_looks_send_the_code_once(self):
        for kills, end, mid in ((20, 1798000000, "5517723_1797999300_2042100_11001_11"), (25, 1798003600, None)):
            code = f"1057641144{kills}"
            self.assertEqual(self.look(kills, code), (True, None))
            known, doc = self.look(kills, code)
            contract.validate(doc)
            self.assertEqual((doc["match"]["matchId"], doc["match"]["replayId"], datetime.fromisoformat(doc["match"]["endedAt"]).timestamp()), (mid, code, end))
            led = Ledger(self.state)
            router = Router([], self.box, compat.LEGACY, led)
            quiet = SimpleNamespace(name="local_cv", committed=lambda t: None, skipped=lambda t, w: None, failed=lambda t, w: self.fail(w))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertTrue(router.send(quiet, "code-1", doc))
                self.assertFalse(router.send(quiet, "code-1", doc))
            self.assertEqual(self.look(kills, code), (False, None))
        self.assertEqual(len(Ledger(self.state).records), 2)          # filled in, not added

    def test_no_guess(self):
        self.assertEqual(self.look(21), (False, None))                # another line
        self.assertEqual(self.look(20, dur=700), (False, None))       # another length
        self.assertEqual(self.look(20, "12"), (False, None))
        led = Ledger(self.state)
        led.add(self.doc(1798009000, 20, None), now=time.time())      # two games with that line
        self.assertEqual(self.look(20), (False, None))


if __name__ == "__main__":
    unittest.main()
