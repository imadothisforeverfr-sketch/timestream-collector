"""The fast live path: region crops, top-band triage OCR, the quick confirming poll once the scoreboard is up, the
watch loop's timing, and finding your scoreboard row by the game's gold highlight. Synthetic frames; stdlib only."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from test_live import Canvas  # noqa: E402
from timestream_collector import cli  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV, gold_share, own_row_score  # noqa: E402
from timestream_collector.local_cv import capture, live  # noqa: E402
from timestream_collector.local_cv import machine as M  # noqa: E402
from timestream_collector.local_cv.parse import Word, parse  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
SCORE = json.loads((FIX / "scoreboard_qp_1080p.json").read_text(encoding="utf-8"))["words"]


class Crop(unittest.TestCase):
    def test_crop_and_2x(self):
        cv = Canvas(40, 30)
        cv.box(10, 5, 20, 15, (200, 100, 50))
        fr = cv.frame()
        c = capture.crop(fr, (8, 4, 22, 16))
        self.assertEqual((c.width, c.height), (14, 12))
        self.assertEqual(live._rgb_at(c, 2, 1), (200, 100, 50))
        self.assertEqual(live._rgb_at(c, 1, 1), (0, 0, 0))
        c2 = capture.crop(fr, (8, 4, 22, 16), 2)
        self.assertEqual((c2.width, c2.height), (28, 24))
        for x, y in ((4, 2), (5, 3)):
            self.assertEqual(live._rgb_at(c2, x, y), (200, 100, 50))
        self.assertEqual(live._rgb_at(c2, 3, 3), (0, 0, 0))
        self.assertEqual(capture.crop(fr, (-5, -5, 100, 100)).width, 40)   # clipped to the frame


class BandOcr:
    """Counts what gets OCR'd: the whole frame, or a box of it (words come back in frame pixels)."""

    def __init__(self, band_words, full_words):
        self.band_words, self.full_words = band_words, full_words
        self.calls = []

    def read(self, bgra, width, height):
        self.calls.append("full")
        return self.full_words

    def read_box(self, frame, box, k=1):
        self.calls.append(("box", k))
        return self.band_words


class Triage(unittest.TestCase):
    def adapter(self, ocr, frames, **c):
        return LocalCV({"local_cv": {"my_name": "FixtureMe", **c}}, state_dir=None, frames=iter(frames), ocr=ocr,
                       clock=lambda: 100.0)

    def test_mid_match_reads_the_top_band_only(self):
        ocr = BandOcr([], SCORE)
        a = self.adapter(ocr, [Canvas().frame()] * 3)
        for _ in range(3):
            list(a.poll())
        self.assertEqual(ocr.calls, [("box", 1)] * 3)
        self.assertIn("ocr_band", a.timing)

    def test_a_trigger_word_in_the_band_reads_the_whole_frame(self):
        ocr = BandOcr([Word("VICTORY", 900, 100, 200, 40)], SCORE)
        a = self.adapter(ocr, [Canvas().frame()])
        list(a.poll())
        self.assertEqual(ocr.calls, [("box", 1), "full"])

    def test_while_the_scoreboard_stays_up_the_band_is_skipped(self):
        ocr = BandOcr([Word("MEDALS", 900, 100, 200, 40)], [Word("MEDALS", 900, 100, 200, 40)])
        a = self.adapter(ocr, [Canvas().frame()] * 4)
        for _ in range(2):
            list(a.poll())
        ocr.full_words = ocr.band_words = []      # the scoreboard closed: back to the band
        list(a.poll())
        list(a.poll())
        self.assertEqual(ocr.calls, [("box", 1), "full", "full", "full", ("box", 1)])

    def test_every_nth_poll_is_full(self):
        ocr = BandOcr([], [])
        a = self.adapter(ocr, [Canvas().frame()] * 4, full_ocr_every=2)
        for _ in range(4):
            list(a.poll())
        self.assertEqual(ocr.calls, [("box", 1), "full", ("box", 1), "full"])

    def test_end_of_match_polls_soon_and_reads_full(self):
        ocr = BandOcr([], SCORE)
        a = self.adapter(ocr, [Canvas().frame()] * 2)
        self.assertIsNone(a.next_delay())
        a.machine.state = M.STABLE
        self.assertEqual(a.next_delay(), a.c["fast_interval_sec"])
        list(a.poll())
        self.assertEqual(ocr.calls[0], "full")


class Watch(unittest.TestCase):
    def test_sleeps_the_rest_of_the_interval_or_less_when_asked(self):
        class Ad:
            name, timing = "x", {}

            def __init__(self):
                self.delay = None

            def next_delay(self):
                return self.delay

        ad = Ad()
        router = mock.Mock(adapters=[ad])
        clock = iter([0.0, 0.3, 10.0, 20.0, 20.1, 30.0])
        with mock.patch.object(cli.time, "monotonic", side_effect=lambda: next(clock)), \
                mock.patch.object(cli.time, "sleep") as sleep:
            cli.watch(router, 1.0, max_polls=2)
            self.assertAlmostEqual(sleep.call_args_list[0].args[0], 0.7)   # 1 s from the START of the poll
            ad.delay = 0.25
            cli.watch(router, 1.0, max_polls=2)
            self.assertAlmostEqual(sleep.call_args_list[1].args[0], 0.15)   # the adapter asked for sooner
        self.assertEqual(router.run.call_count, 4)


class TellState(unittest.TestCase):
    def test_live_json_says_when_you_play(self):
        with tempfile.TemporaryDirectory() as d:
            ad = LocalCV({}, state_dir=Path(d))
            f = Path(d) / "live.json"
            said = lambda: json.loads(f.read_text(encoding="utf-8"))
            on = [False]
            ad._playing = lambda now: on[0]
            ad._tell_state(100.0)
            self.assertEqual((said()["v"], said()["playing"]), (1, False))
            f.unlink()
            ad._tell_state(500.0)
            self.assertFalse(f.exists())            # nothing new: not written again
            on[0] = True
            ad._tell_state(501.0)
            self.assertTrue(said()["playing"])
            f.unlink()
            ad._tell_state(505.0)
            self.assertFalse(f.exists())
            ad._tell_state(511.0)
            self.assertTrue(said()["playing"])      # still playing: again every SAY_SEC
            self.assertLess(abs(said()["t"] - time.time()), 5)
            on[0] = False
            ad._tell_state(512.0)
            self.assertFalse(said()["playing"])


class GoldRow(unittest.TestCase):
    def frame_with_gold(self, y):
        cv = Canvas()
        for w in SCORE:
            if abs(w["y"] - y) < 8 and any(ch.isdigit() for ch in w["t"]):
                cv.box(w["x"], w["y"], w["x"] + w["w"], w["y"] + w["h"], (230, 160, 40))
        return cv.frame()

    def test_own_row_by_gold_numbers_without_my_name(self):
        f = self.frame_with_gold(240)
        rd = parse(SCORE, 1920, 1080, "", row_hilite=lambda line: gold_share(f, line))
        self.assertEqual(rd.stats.get("kills"), 18)
        self.assertEqual(rd.hero_name, "Hela")

    def test_own_row_by_its_lighter_lilac_background(self):
        cv = Canvas()
        cv.box(0, 0, 1920, 1080, (60, 40, 120))                 # every row: the darker purple
        cv.box(200, 226, 1700, 272, (140, 110, 230))            # yours: lighter lilac (measured on your screenshot)
        f = cv.frame()
        rd = parse(SCORE, 1920, 1080, "", row_hilite=lambda line: own_row_score(f, line))
        self.assertEqual(rd.stats.get("kills"), 18)

    def test_no_gold_no_row(self):
        f = Canvas().frame()
        rd = parse(SCORE, 1920, 1080, "", row_hilite=lambda line: gold_share(f, line))
        self.assertEqual(rd.stats, {})
        self.assertIn("my_name", rd.note)


if __name__ == "__main__":
    unittest.main()
