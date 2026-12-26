"""A kill feed picture cut while its row was still sliding in: named after the match, never guessed."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timestream_collector.local_cv import calibration, feed as fd, heroart  # noqa: E402
from timestream_collector.local_cv.track import MatchTracker  # noqa: E402

PX, PY = heroart.FEED_PAD


def scene(seed: int) -> np.ndarray:
    """A made-up kill feed crop: a drawing of big coloured blocks (as different from another seed's as two heroes are) on a bare row."""
    out = np.zeros((fd.CROP_H, fd.CROP_W, 3), np.uint8)
    pic = np.repeat(np.repeat(np.random.default_rng(seed).integers(0, 255, (5, 9, 3)), 4, 0), 4, 1)[:, :heroart.FEED_W]
    out[fd.WIN_Y:fd.WIN_Y + heroart.FEED_H, fd.WIN_X:fd.WIN_X + heroart.FEED_W] = pic
    return out


def label(crop: np.ndarray) -> np.ndarray:
    """The part that is kept as a labelled picture."""
    return crop[fd.WIN_Y - PY:fd.WIN_Y + heroart.FEED_H + PY, fd.WIN_X - PX:fd.WIN_X + heroart.FEED_W + PX]


def slid(a: np.ndarray, rows: int) -> np.ndarray:
    return np.roll(a, rows, 0)


class FarLooks(unittest.TestCase):
    def setUp(self):
        self.art = heroart.HeroArt()
        for i in range(6):
            self.art.add("feed", str(1011 + i), label(scene(i)))

    def test_a_sliding_row_is_named(self):
        for rows in (-9, -8, 8, 9):
            self.assertIsNone(self.art.match_feed(slid(scene(2), rows), fd.WIN_X, fd.WIN_Y)[0], rows)
            self.assertEqual(self.art.match_far(slid(scene(2), rows), fd.WIN_X, fd.WIN_Y)[0], "1013", rows)

    def test_an_unknown_hero_or_a_wall_is_not(self):
        self.assertIsNone(self.art.match_far(slid(scene(40), 5), fd.WIN_X, fd.WIN_Y)[0])
        self.assertIsNone(self.art.match_far(np.full((fd.CROP_H, fd.CROP_W, 3), 90, np.uint8), fd.WIN_X, fd.WIN_Y)[0])
        self.assertEqual(heroart.HeroArt().match_far(scene(1), fd.WIN_X, fd.WIN_Y), (None, 0.0))

    def test_the_packed_heroes_are_never_taken_for_another(self):
        art = heroart.HeroArt()
        art.add_packed(calibration.DATA / "heroart.npz")
        for hid in list(dict.fromkeys(art.feed_ids))[::9]:
            i = art.feed_ids.index(hid)
            other = heroart.HeroArt()
            other.feed_ids = [h for h in art.feed_ids if h != hid]
            other._f = [f for h, f in zip(art.feed_ids, art._f) if h != hid]
            pic = np.zeros((fd.CROP_H, fd.CROP_W, 3), np.float32)
            pic[fd.WIN_Y:fd.WIN_Y + heroart.FEED_H, fd.WIN_X:fd.WIN_X + heroart.FEED_W] = art._f[i]
            self.assertIsNone(other.match_far(slid(pic, 7), fd.WIN_X, fd.WIN_Y)[0], hid)

    def test_the_tracker_fills_only_what_is_missing_and_asks_once(self):
        t = MatchTracker(art=self.art)
        row = lambda by, of: SimpleNamespace(by_art=by, of_art=of)      # noqa: E731
        cut = slid(scene(3), 6)
        t.kf.kills = [SimpleNamespace(row=row(cut, scene(1)), by_hero=None, of_hero="1099"), SimpleNamespace(row=row(None, cut), by_hero=None, of_hero=None),
                      SimpleNamespace(row=row(slid(scene(50), 4), None), by_hero=None, of_hero=None)]
        t._far_looks()
        self.assertEqual([(k.by_hero, k.of_hero) for k in t.kf.kills], [("1014", "1099"), (None, "1014"), (None, None)])
        self.assertEqual(len(t._far), 2)
        t.kf.kills = [SimpleNamespace(row=row(scene(60), None), by_hero=None, of_hero=None, seen=3)]
        self.assertEqual(len(t.unknown_art()), 1)          # the picture is kept, to be labelled
        t.kf.kills = []
        t._far_looks()
        self.assertEqual(len(t._far), 2)


if __name__ == "__main__":
    unittest.main()
