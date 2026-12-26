"""The banned heroes on the end scoreboard of a ranked match. Made-up screens with the packed hero pictures: nobody has
saved a real ranked scoreboard yet, so the place and size of the pictures are guesses the reader has to cope with."""
import contextlib
import io
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_match_page import HEROES, OWN, frame, scoreboard  # noqa: E402
from timestream_collector import contract, sample  # noqa: E402
from timestream_collector.adapters import local_cv as lc  # noqa: E402
from timestream_collector.local_cv import board as bd, calibration, digits, heroart  # noqa: E402

ART = heroart.HeroArt()
ART.add_packed(calibration.DATA / "heroart.npz")


def screen(size: int, heroes: list[int], s: float = 1.0):
    """A scoreboard with BANS and hero pictures `size` units high to the right of it."""
    px = scoreboard(int(1920 * s), int(1080 * s))
    x, y = int(900 * s), int(50 * s)
    w, h = int(round(size * heroart.FEED_W / heroart.FEED_H * s)), int(round(size * s))
    px[0:int(110 * s)] = np.random.default_rng(5).integers(0, 90, (1, 1, 3))
    for i, k in enumerate(heroes):
        f = ART._f[k].astype(np.float32)
        px[y:y + h, x + i * (w + int(12 * s)):][:, :w] = digits.resize(f, w, h)
    word = {"t": "BANS", "x": x - 90 * s, "y": y + h / 2 - 10 * s, "w": 70 * s, "h": 20 * s}
    return frame(px, 1), [word]


def picks(n: int) -> list[int]:
    out: list[int] = []
    for i, h in enumerate(ART.feed_ids):
        if h not in [ART.feed_ids[o] for o in out]:
            out.append(i)
    return out[3:3 + n]


class Bans(unittest.TestCase):
    def test_reads_them_at_sizes_nobody_measured(self):
        for size, s in ((30, 1.0), (40, 1.0), (50, 1.0), (40, 2 / 3), (40, 4 / 3)):
            want = picks(4)
            f, words = screen(size, want, s)
            _h, got = bd.read_bans(bd.bans_area(f, words), bd.scale(f), ART)
            self.assertFalse(set(got) - {ART.feed_ids[i] for i in want})       # never a wrong hero
            self.assertEqual(len(got), 4, (size, s))

    def test_nothing_there_nothing_said(self):
        f, words = screen(40, [])
        self.assertEqual(bd.read_bans(bd.bans_area(f, words), 1.0, ART)[1], [])
        noise = np.random.default_rng(2).integers(0, 255, (200, 880, 3)).astype(np.float32)
        self.assertEqual(bd.read_bans(noise, 1.0, ART)[1], [])
        self.assertIsNone(bd.bans_area(f, [{"t": "KILLS", "x": 1, "y": 1, "w": 1, "h": 1}]))

    def test_both_frames_must_agree_and_trouble_never_costs_the_match(self):
        a = lc.LocalCV.__new__(lc.LocalCV)
        a._art = ART
        end = type("E", (), {})()
        f, words = screen(40, picks(3))
        g, words2 = screen(40, picks(2))
        end.bans = [(bd.bans_area(f, words), 1.0), (bd.bans_area(g, words2), 1.0)]
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertLessEqual(set(a._bans(end)), {ART.feed_ids[i] for i in picks(2)})
            end.bans = [("not a picture", 1.0)]
            self.assertEqual(a._bans(end), [])

    def test_read_beside_the_poll_gives_the_same_and_notes_what_it_saw(self):
        a = lc.LocalCV.__new__(lc.LocalCV)
        a._art = ART
        end = lc.EndScreen(1.0)
        f, words = screen(40, picks(4))
        for _ in range(2):
            end.bans.append((bd.bans_area(f, words), 1.0))
            end.look(ART)
        with contextlib.redirect_stderr(io.StringIO()):
            got = a._bans(end)
        self.assertEqual(set(got), {ART.feed_ids[i] for i in picks(4)})
        self.assertEqual(len(end.bans_seen), 2)
        self.assertTrue(any(z["best"] for z in end.bans_seen[0]["sizes"]))
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            a.state_dir = Path(t) / "state"
            r = type("R", (), {"match_id": "1_2_3_4_5", "mode_text": "Competitive", "result": "win"})()
            for _ in range(12):
                a._note_seen(end, r, 1.0, {"lobby": [{"award": "MVP"}, {}]})
            seen = json.loads((a.state_dir / "board_seen.json").read_text(encoding="utf-8"))["seen"]
            self.assertEqual((len(seen), seen[-1]["bansWord"], seen[-1]["awards"]), (10, 2, ["MVP"]))

    def test_one_bad_part_does_not_cost_the_others(self):
        tl = {"v": 1, "lob": [{"s": 0, "me": 1, "h": [None]}], "kl": [[3.0, 1, 0, -1, "1036", "1047"]], "ft": [{"s": 1, "e": 2, "w": 1, "us": 1, "th": 0}], "uc": [[1, 900]]}
        a = lc.LocalCV.__new__(lc.LocalCV)
        doc = {**sample.make(), "timeline": tl}
        with contextlib.redirect_stderr(io.StringIO()):
            out = a._keep_match_safe(None, doc)
        contract.validate(out)
        self.assertEqual(out["timeline"]["kl"], [[3.0, 1, -1, -1, "1036", "1047"]])
        self.assertEqual((len(out["timeline"]["ft"]), "uc" in out["timeline"]), (1, False))
        self.assertEqual(out["match"], doc["match"])
        self.assertIn("only timeline.lob, timeline.uc", out["source"]["liveDropped"])

    def test_contract(self):
        doc = sample.make()
        doc["match"]["bans"] = ["1036", "1047"]
        contract.validate(doc)
        for bad in (["1036", "1036"], ["x"], [1036], "1036", [f"{1000 + i}" for i in range(13)]):
            doc["match"]["bans"] = bad
            with self.assertRaises(contract.ContractError):
                contract.validate(doc)


if __name__ == "__main__":
    unittest.main()
