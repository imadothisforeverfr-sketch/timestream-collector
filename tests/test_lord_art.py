"""The Lord icons made from the wiki's pictures (tools/lord_art.py) and what is packed of them."""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lord_art  # noqa: E402
from timestream_collector.local_cv import heroart  # noqa: E402
from timestream_collector.local_cv.parse import NAMES  # noqa: E402


class LordArt(unittest.TestCase):
    def test_a_window_for_every_place(self):
        rng = np.random.default_rng(1)
        icon = np.dstack([np.kron(rng.integers(0, 255, (15, 15, 3)), np.ones((10, 10, 1))), np.full((150, 150), 255)])
        w = lord_art.windows(icon.astype(np.uint8))
        self.assertEqual(len(w), len(lord_art.WINDOWS))
        self.assertTrue(all(x.shape == (heroart.FEED_H + 2 * heroart.FEED_PAD[1], heroart.FEED_W + 2 * heroart.FEED_PAD[0], 3) for x in w))
        self.assertGreater(min(float(x.std()) for x in w), 10)      # inside the icon, not the padding

    def test_every_hero_has_a_kill_feed_picture(self):
        with np.load(ROOT / "timestream_collector" / "data" / "heroart.npz") as z:
            have = set(z["feed_ids"].tolist())
        self.assertEqual([h["name"] for h in NAMES["heroes"] if h["id"] not in have], [])


if __name__ == "__main__":
    unittest.main()
