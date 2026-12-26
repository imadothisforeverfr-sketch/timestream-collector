"""Between two full polls the kill feed corner alone is read, only while kills are coming in."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from timestream_collector import config
from timestream_collector.adapters import local_cv as lc
from timestream_collector.local_cv import capture
from timestream_collector.local_cv.capture import Frame


class FightFeed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 100.0
        self.grabs, self.fed = [], []
        ocr = SimpleNamespace(read_box=lambda f, box, k=1: [lc.Word("abc", 10, 20, 30, 12)])
        self.a = lc.LocalCV(config.load(None), state_dir=Path(self.tmp.name), ocr=ocr, clock=lambda: self.now)
        self.a._rect = (50, 60, 2560, 1440)
        self.a._full_at = 100.0
        self.kill = SimpleNamespace(last=99.0)
        self.a.tracker = SimpleNamespace(kf=SimpleNamespace(kills=[self.kill]),
                                         feed_only=lambda t, px, ws: self.fed.append((t, px, ws)))
        p = mock.patch.object(capture, "grab", lambda r: self.grabs.append(r) or Frame(b"\x07" * (r[2] * r[3] * 4), r[2], r[3]))
        p.start()
        self.addCleanup(p.stop)

    def test_reads_only_the_corner_in_a_fight(self):
        self.now = 100.6
        self.assertEqual(self.a.next_delay(), lc.FEED_SEC)
        self.assertEqual(list(self.a.poll()), [])
        self.assertEqual(len(self.grabs), 2)
        self.assertLess(self.grabs[1][2] * self.grabs[1][3], 2560 * 1440 * 0.01)      # the word that says whose view it is
        self.assertEqual(self.grabs[1][:2], (50 + 200, 60 + 80))
        left, top, w, h = self.grabs[0]
        self.assertEqual((left + w, top), (50 + 2560, 60))            # the window's top right corner, not the whole screen
        self.assertLess(w * h, 2560 * 1440 * 0.1)
        t, px, ws = self.fed[0]
        self.assertEqual((t, px.shape), (100.6, (1440, 2560, 3)))
        self.assertEqual((int(px[5, 2550, 0]), int(px[5, 100, 0]), int(px[1000, 2550, 0])), (7, 0, 0))
        self.assertEqual((ws[0].x, ws[0].y), (2560 - w + 10, 20))     # word places are the window's

    def test_no_extra_reads_without_a_fight_or_on_the_end_screen(self):
        self.now = 100.0 + lc.FIGHT_SEC
        self.assertIsNone(self.a.next_delay())
        self.now = 100.6
        self.a.machine.state = lc.STABLE
        self.assertFalse(self.a._fight(self.now))

    def test_the_full_poll_still_comes_on_time(self):
        self.now = 100.0 + float(self.a.c["interval_sec"])
        with mock.patch.object(capture, "find_window", lambda _t: None):
            list(self.a.poll())
        self.assertEqual(self.grabs, [])      # a full poll (the window is gone here), not a corner read
        self.assertEqual(self.fed, [])
        self.assertEqual(self.a._full_at, self.now)


class LoadingCard(unittest.TestCase):
    """The mode is only written on the loading screen."""
    def test_words(self):
        from timestream_collector.local_cv.board import card_mode
        for text, want in (("QUICK MATCH - DOMINATION", "Quick Play"), ("Q U I C K M A T C H - C O N V O Y", "Quick Play"),
                           ("COMPETITIVE - CONVERGENCE", "Competitive"), ("ARCADE - DOMINATION", ""), ("GOD QUARRY", None), ("", None)):
            self.assertEqual(card_mode(text), want, text)

    def test_belongs_to_its_match(self):
        with tempfile.TemporaryDirectory() as d:
            a = lc.LocalCV(config.load(None), state_dir=Path(d), ocr=SimpleNamespace())
            card = (300.0, "Quick Play")
            self.assertIsNone(a._card_mode(None, 1000, 600))
            self.assertEqual(a._card_mode(card, 1000, 600), "Quick Play") # 100 s before the clock started
            self.assertIsNone(a._card_mode(card, 3000, 600))              # an older match's card
            self.assertIsNone(a._card_mode(card, 1000, None))


class NoScoreboard(unittest.TestCase):
    """You left at the line-up: result, map and length from there, your numbers from the last look at Tab."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1000.0
        self.a = a = lc.LocalCV(config.load(None), state_dir=Path(self.tmp.name), ocr=SimpleNamespace(), clock=lambda: self.now)
        self.reset = []
        ev = [{"at": 100.0, "type": "kill"}, {"at": 580.0, "type": "kill"}, {"at": 590.0, "type": "death"}]
        a.tracker = SimpleNamespace(finish=lambda *q: {"events": ev, "timeline": None, "heroes": []}, unknown_art=lambda: [], learned=[],
                                    take_proficiency=lambda: None, reset=lambda: self.reset.append(1), kf=SimpleNamespace(kills=[]))
        a._frame = lambda: SimpleNamespace(width=2560, height=1440)
        a._ocr_words = lambda f: ([], True)
        a.read = lambda f, w: lc.Reading(note="nothing")
        a._ensure_tracker = lambda f: None
        a._end_screen = lambda f, w, r, now: r
        a._side_reads = lambda *q: None
        a._live = lambda *q: None
        a._line = lc.LineUp(990.0, 1000.0, "win")
        a._line.n = 2
        a._line.votes = {"map": lc.Counter({"Midtown": 2}), "mapType": lc.Counter({"Convoy": 2}), "durationSec": lc.Counter({600: 2})}
        a._tab = (960.0, "1059", {"kills": 10, "deaths": 2, "assists": 3, "damageDealt": 9000})
        a._card = (330.0, "Quick Play")

    def test_saved_with_what_was_seen(self):
        self.assertEqual(self.a.poll(), [])               # still there
        self.now = 1013.0
        docs = self.a.poll()
        self.assertEqual(len(docs), 1)
        m, me, src = docs[0][1]["match"], docs[0][1]["me"], docs[0][1]["source"]
        self.assertEqual((m["mode"], m["map"], m["durationSec"], m["result"]), ("Quick Play", "Midtown", 600, "win"))
        self.assertEqual((me["kills"], me["deaths"], me["assists"], me["heroIds"]), (11, 3, 3, ["1059"]))      # 1 kill, 1 death after Tab (at 570 s)
        self.assertTrue(src["needs_review"])
        self.now = 1030.0
        self.assertEqual(self.a.poll(), [])               # once
        self.assertEqual(self.reset, [1])

    def test_not_without_a_late_look_at_tab(self):
        """... unless your own HUD was watched for minutes, up to the end: then the match counts, without your line."""
        self.a._tab = (700.0, "1059", self.a._tab[2])
        self.now = 1013.0
        self.assertEqual(self.a.poll(), [])

    def test_without_tab_when_your_hud_was_watched(self):
        a = self.a
        for last, want in ((980.0, 1), (700.0, 0)):
            a._tab, a._sent_at, self.now = None, float("-inf"), 1013.0
            a._line = lc.LineUp(990.0, 1000.0, "loss")
            a._line.n, a._line.votes = 2, {"durationSec": lc.Counter({600: 2})}
            a._line.match_id = f"5513818_{400 if last else 0}_1101216_11001_12"
            a.tracker.last_played, a.tracker.played, a.tracker.hero_at = lambda: last, lambda f: ({"1059": 500.0}, 0.0), lambda t: "1059"
            docs = a.poll()
            self.assertEqual(len(docs), want)
            if want:
                d = docs[0][1]
                self.assertEqual((d["match"]["result"], d["match"]["map"], d["me"]["heroIds"], d["me"]["kills"]), ("loss", "Hall Of Djalia", ["1059"], None))

    def test_not_while_the_scoreboard_is_being_read(self):
        self.a._end = lc.EndScreen(1001.0)
        self.now = 1013.0
        self.assertIsNone(self.a._no_board(self.now))
        self.assertIsNotNone(self.a._line)

    def test_line_up_after_a_sent_scoreboard_is_that_match(self):
        self.a._line, self.a._sent_at = None, 990.0
        self.a._note_line_up(SimpleNamespace(width=2560, height=1440), "win", 1000.0)
        self.assertIsNone(self.a._line)


class LoadingScreen(unittest.TestCase):
    def test_misread_letters(self):
        from timestream_collector.local_cv.board import card_mode
        for s in ("QUICK MATCH - DOMINATION", "OUICK MATCH nDMINATION", "QUICKMATCHNDMINATICN", "QUICK MATCH - CONVOY", "QUICK MATCH CONVERGENCE"):
            self.assertEqual(card_mode(s), "Quick Play", s)
        self.assertEqual(card_mode("COMPETITIVE - CONVOY"), "Competitive")
        self.assertEqual(card_mode("ARCADE - DOMINATION"), "")
        for s in ("", "QUICK MATCH", "NATION", "VICTORY"):
            self.assertIsNone(card_mode(s), s)


class TabLine(unittest.TestCase):
    def test_words(self):
        from timestream_collector.local_cv import board as bd
        s, up = 1440 / 1080, 2
        at = lambda text, x: lc.Word(text, (x + 430 + 6 / s) * s * up - 20, 10, 40, 20)
        got = bd.tab_line([at("500/0", -340), at("2,286", -225), at("1,509", -87), at("junk", 47)], s, up)
        self.assertEqual(got, {"accuracy": 50, "damageDealt": 2286, "damageBlocked": 1509})


if __name__ == "__main__":
    unittest.main()
