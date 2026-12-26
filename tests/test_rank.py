"""Your rank after a ranked match, and the one-time import of your past games. Made-up words, names and IDs only."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from timestream_collector import baseline, cli  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.local_cv import rank  # noqa: E402
from timestream_collector.local_cv.capture import Frame  # noqa: E402
from timestream_collector.local_cv.parse import Word  # noqa: E402

ME, OTHER = "123456789", "987654321"


def screen(*lines: str) -> list[Word]:
    out = []
    for i, ln in enumerate(lines):
        x = 400
        for t in ln.split():
            out.append(Word(t, x, 200 + 90 * i, 14 * len(t), 30))
            x += 14 * len(t) + 12
    return out


class Reading(unittest.TestCase):
    def test_reads_rank_points_and_change(self):
        r = rank.read_rank(screen("PLATINUM II", "40/100", "+23"), "win")
        self.assertEqual(r, {"level": 11, "name": "Platinum II", "points": 40, "delta": 23, "score": 4040})
        self.assertEqual(rank.read_rank(screen("BRONZE III 80/100 -18"), "loss")["score"], 3080)
        self.assertEqual(rank.read_rank(screen("CELESTIAL I", "+ 9"), "win")["level"], 21)

    def test_roman_numbers_as_ocr_writes_them(self):
        for t, lv in (("GOLD Ill", 7), ("GOLD ll", 8), ("GOLD l", 9), ("Gold 1II", 7), ("GRANDMASTER II", 17)):
            self.assertEqual(rank.read_rank(screen(t, "+20"), "win")["level"], lv, t)

    def test_top_ranks_have_no_running_total(self):
        r = rank.read_rank(screen("ONE ABOVE ALL", "+12"), "win")
        self.assertEqual((r["level"], r["score"], r["name"]), (23, None, "One Above All"))

    def test_someone_elses_rank_is_never_read(self):
        self.assertIsNone(rank.read_rank(screen("PLATINUM II", "40/100"), "win"))          # a career page: no change on it
        self.assertIsNone(rank.read_rank(screen("PLATINUM II", "+23"), "loss"))            # the wrong way for your result
        self.assertIsNone(rank.read_rank(screen("GOLD I", "DIAMOND III", "SILVER II", "+23"), "win"))
        self.assertIsNone(rank.read_rank(screen("GOLD I", "DIAMOND III", "+23"), "win"))   # not neighbours
        self.assertIsNone(rank.read_rank(screen("GOLDEN I", "+23"), "win"))

    def test_up_and_down_a_division(self):
        self.assertEqual(rank.read_rank(screen("GOLD I", "PLATINUM III", "+23"), "win")["level"], 10)
        self.assertEqual(rank.read_rank(screen("GOLD I", "PLATINUM III", "-23"), "loss")["level"], 9)

    def test_the_whole_change_not_its_parts(self):
        self.assertEqual(rank.read_rank(screen("GOLD I", "+23", "PERFORMANCE BONUS +4"), "win")["delta"], 23)

    def test_trace_keeps_no_names(self):
        t = rank.trace(screen("SomePlayer99 PLATINUM II", "123456789 40/100 +23", "Hello_World"), 1920, 1080)
        self.assertEqual({x[0] for x in t}, {"PLATINUM", "II", "40/100", "+23"})
        self.assertEqual(rank.trace(screen("SomePlayer 40/100"), 1920, 1080), [])

    def test_every_division_name(self):
        self.assertEqual([rank.level_name(i) for i in (1, 3, 10, 11, 21, 22, 23)],
                         ["Bronze III", "Bronze I", "Platinum III", "Platinum II", "Celestial I", "Eternity", "One Above All"])


class Watch(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = Path(self.t.name)
        self.addCleanup(self.t.cleanup)

    def file(self, name="rank.json"):
        return json.loads((self.d / name).read_text(encoding="utf-8"))

    def test_the_value_that_stands_still_counts(self):
        w = rank.RankWatch(self.d)
        w.start(100, 98, "win", "1_2_3")
        for i, p in enumerate((20, 27, 35, 40)):
            self.assertIsNone(w.feed(101 + i, screen("PLATINUM II", f"{p}/100", "+23"), 1920, 1080))
        self.assertEqual(w.feed(105, screen("PLATINUM II", "40/100", "+23"), 1920, 1080)["points"], 40)
        self.assertIsNone(w.feed(106, screen("PLATINUM II", "40/100", "+23"), 1920, 1080))
        w.stop()
        self.assertEqual([(r["t"], r["score"], r["delta"], r["matchId"]) for r in self.file()["readings"]], [(98, 4040, 23, "1_2_3")])
        self.assertEqual(self.file("rank_seen.json")["read"]["points"], 40)

    def test_a_later_better_reading_replaces_the_first(self):
        w = rank.RankWatch(self.d)
        w.start(100, 98, "win", None)
        for i in range(2):
            w.feed(101 + i, screen("PLATINUM II", "+23"), 1920, 1080)
        for i in range(2):
            w.feed(103 + i, screen("PLATINUM II", "40/100", "+23"), 1920, 1080)
        for i in range(2):
            w.feed(105 + i, screen("PLATINUM II", "+23"), 1920, 1080)
        self.assertEqual([r["points"] for r in self.file()["readings"]], [40])

    def test_fits_the_total_before(self):
        w = rank.RankWatch(self.d)
        for t, p, res, fits in ((1000, 40, "win", None), (2000, 63, "win", True), (9000, 90, "win", False)):
            w.start(t, t, res, None)
            for i in range(2):
                w.feed(t + i, screen("PLATINUM II", f"{p}/100", "+23"), 1920, 1080)
            self.assertEqual(self.file()["readings"][-1].get("fits"), fits)

    def test_only_for_a_while(self):
        w = rank.RankWatch(self.d)
        self.assertFalse(w.active(5))
        w.start(100, 98, "win", None)
        self.assertTrue(w.active(100 + rank.RANK_SEC))
        self.assertFalse(w.active(101 + rank.RANK_SEC))

    def test_the_adapter_reads_only_after_a_ranked_match(self):
        now = [1000.0]
        a = LocalCV({}, state_dir=self.d, frames=iter(()), ocr=None, clock=lambda: now[0])
        f = Frame(b"\0" * 4 * 16, 4, 4) if Frame.__init__.__code__.co_argcount == 4 else None
        f = f or type("F", (), {"width": 1920, "height": 1080})()
        off = type("R", (), {"is_scoreboard": False})()
        ws = screen("PLATINUM II", "40/100", "+23")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            for _ in range(3):
                a._read_rank(f, ws, off, now[0])
            self.assertFalse((self.d / "rank.json").exists())
            a._rank.start(1000, 999, "win", None)
            for _ in range(3):
                a._read_rank(f, ws, off, now[0])
            self.assertTrue((self.d / "rank.json").exists())
            a._read_rank(f, ws, off, 1200.0)
        self.assertIsNone(a._rank.on)
        self.assertIn("Platinum II, 40 points, +23", out.getvalue())


def page(uid: str = ME, games=((1, "win"), (2, "loss"))) -> str:
    """A page in the site's shape: one flat list, every value the place of another."""
    d: list = []

    def put(v):
        i = len(d)
        d.append(None)
        d[i] = {k: put(x) for k, x in v.items()} if isinstance(v, dict) else [put(x) for x in v] if isinstance(v, list) else v
        return i
    t = int(time.time()) - 9000
    hist = []
    for n, (gm, res) in enumerate(games):
        number = "1272684" if gm == 2 else "1235344"
        hist.append({"match_uid": f"55_{t + n * 1000}_{number}_11001_11", "match_time_stamp": t + n * 1000 + 700, "match_play_duration": 600.4,
                     "game_mode_id": gm, "mvp_uid": int(OTHER), "match_player": {
                         "player_uid": int(uid), "is_win": int(res == "win"), "k": 20, "d": 3, "a": 4, "player_hero": {"hero_id": 1036},
                         "dynamic_fields": {"add_score": -20.39 if res == "loss" else 13.6, "new_score": 3902.7, "new_level": 10, "level": 10}}})
    put({"match_history": hist, "heroes_ranked": {}, "teammates": [{"info": {"nick_name": "SomeoneElse", "player_uid": int(OTHER)}, "matches": 3}],
         "heroes_unranked": {"1036": {"matches": 9, "win": 6, "kills": 78, "deaths": 33, "assists": 13, "damage": 42255.3, "heal": 220.6, "play_time": 3820.6}}})
    put({"rank_game_season": {"1001023": json.dumps({"battle_count": 5, "win_count": 2, "level": 10, "max_level": 10, "rank_score": 3902.7,
                                                     "max_rank_score": 3960.2, "update_time": t}), "2001023": json.dumps({"battle_count": 9})}})
    return f'<html><script type="application/json" id="__NUXT_DATA__">{json.dumps(d)}</script></html>'


class Import(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = Path(self.t.name)
        self.addCleanup(self.t.cleanup)

    def test_keeps_your_part_only(self):
        b, fresh = baseline.run(ME, self.d, lambda u: page())
        self.assertTrue(fresh)
        self.assertEqual([(g["mode"], g["result"], g["k"], g["hero"], g["dur"]) for g in b["games"]],
                         [("Quick Play", "win", 20, "1036", 600), ("Competitive", "loss", 20, "1036", 600)])
        self.assertEqual((b["games"][1]["level"], b["games"][1]["score"], b["games"][1]["add"]), (10, 3902.7, -20.4))
        self.assertNotIn("level", b["games"][0])
        self.assertEqual(list(b["seasons"]), ["23"])
        text = (self.d / "baseline.json").read_text(encoding="utf-8")
        for x in (ME, OTHER, "SomeoneElse", "uid", "nick"):
            self.assertNotIn(x, text)

    def test_one_time_only(self):
        asked = []
        fetch = lambda u: asked.append(u) or page()      # noqa: E731
        for again in (False, False, True):
            baseline.run(ME, self.d, fetch, again=again)
        self.assertEqual(asked, [baseline.URL.format(ME)] * 2)
        baseline.run(OTHER, self.d, lambda u: asked.append(u) or page(OTHER))       # another account: its own import
        self.assertEqual(len(asked), 3)

    def answers(self, pages=3, stop_at=None):
        t = int(time.time()) - 90000
        asked = []

        def ask(path, body):
            asked.append((path, body))
            if stop_at is not None and len(asked) > stop_at:
                raise OSError("403")
            if path.endswith("/heroes"):
                per = {"kills": 20.0, "deaths": 4.0, "assists": 3.0, "damage": 12000.0, "damage_blocked": 5000.0, "healing": 0.0, "finals": 9.0}
                return [{"hero_id": 1036, "competitive": None, "quickplay": {"games": 28, "wins": 13, "accuracy": 32.9, "mvps": 1, "svps": 0,
                                                                            "per_game": per, "per_10": {k: v * 1.25 for k, v in per.items()}}}]
            i = int(body.get("cursor") or 0)
            if body["season"] != 23:
                return {"matches": [], "next_cursor": None}
            return {"next_cursor": str(i + 1) if i + 1 < pages else None, "matches": [
                {"match_uid": f"55_{t - i * 1000}_1235344_11001_12", "is_win": True, "game_mode_id": 1, "timestamp": t - i * 1000 + 700, "score_change": 17,
                 "rank_level": 1, "rank_score": 3690.66, "kills": 27, "deaths": 6, "assists": 4, "is_mvp": True, "is_svp": False,
                 "team_score": {"player": 2, "opponent": 0}, "hero_id": 1036, "placement": 1, "teammate_name": "SomeoneElse", "player_uid": int(OTHER)}]}
        return ask, asked

    def test_rivalsdata_adds_games_and_numbers(self):
        ask, asked = self.answers()
        b, _ = baseline.run(ME, self.d, lambda u: page(), ask=ask, pause=lambda s: None)
        self.assertEqual((len(b["games"]), b["from"]), (5, ["rivalstracker", "RivalsData"]))
        self.assertEqual((b["games"][0]["award"], b["games"][0]["score_text"], b["games"][0]["place"]), ("MVP", "2-0", 1))
        self.assertNotIn("level", b["games"][0])
        h = b["heroes"]["quick"]["1036"]
        self.assertEqual((h["matches"], h["damage"], h["play_time"]), (28, 336000.0, 13440.0))
        self.assertTrue(all(body["uid"] == int(ME) for _p, body in asked))
        text = (self.d / "baseline.json").read_text(encoding="utf-8")
        for x in (ME, OTHER, "SomeoneElse", "uid", "teammate"):
            self.assertNotIn(x, text)

    def test_rivalsdata_is_asked_a_few_times_only(self):
        ask, asked = self.answers(pages=50)
        baseline.run(ME, self.d, lambda u: page(), ask=ask, pause=lambda s: None)
        self.assertEqual(len(asked), baseline.RD_ASKS)

    def test_rivalsdata_refusing_costs_nothing(self):
        for stop, games in ((0, 2), (2, 3)):
            ask, asked = self.answers(stop_at=stop)
            with contextlib.redirect_stderr(io.StringIO()):
                b, _ = baseline.run(ME, self.d, lambda u: page(), ask=ask, pause=lambda s: None, again=True)
            self.assertEqual((len(b["games"]), len(asked)), (games, stop + 1))       # not asked again after a no

    def test_a_game_on_both_sites_is_one(self):
        rt = {"games": [{"id": "x", "t": 5, "dur": 600, "k": 3, "map": None}], "heroes": {}}
        b = baseline.merge(rt, [{"id": "x", "t": 5, "dur": 590, "k": 3, "map": "Midtown", "award": "SVP"}], {})
        self.assertEqual(b["games"], [{"id": "x", "t": 5, "dur": 600, "k": 3, "map": "Midtown", "award": "SVP"}])

    def test_plain_errors(self):
        def down(_u):
            raise OSError("no connection")
        for uid, fetch in (("abc", None), ("", None), (ME, down), (ME, lambda u: "<html>"), (ME, lambda u: page(OTHER).replace("rank_game_season", "x"))):
            with self.assertRaises(baseline.ImportFailed):
                baseline.run(uid, self.d, fetch)
        self.assertFalse((self.d / "baseline.json").exists())

    def test_command(self):
        class A:
            import_me, again = ME, False
        out = []
        for _ in range(2):
            with contextlib.redirect_stdout(io.StringIO()) as o:
                self.assertEqual(cli.import_me(A, {}, self.d, fetch=lambda u: page(), ask=None), 0)
            out.append(json.loads(o.getvalue()))
        self.assertEqual([(x["ok"], x["fresh"], x["games"], x["seasons"], x["heroes"]) for x in out], [(True, True, 2, 1, 1), (True, False, 2, 1, 1)])

    def test_last_total(self):
        b, _ = baseline.run(ME, self.d, lambda u: page())
        self.assertEqual(baseline.last_total(b), 3902.7)
        self.assertEqual(baseline.last_total(b, [{"t": time.time(), "score": 3930}]), 3930)
        self.assertIsNone(baseline.last_total(None))

    def test_a_digit_too_many_is_doubted(self):
        b, _ = baseline.run(ME, self.d, lambda u: page())
        self.assertEqual(baseline.doubtful(b, "1036", 600, {"damageDealt": 76330, "kills": 20, "healingGiven": 0}), ["damageDealt"])
        self.assertEqual(baseline.doubtful(b, "1036", 600, {"damageDealt": 14000, "kills": 35, "deaths": 11}), [])
        self.assertEqual(baseline.doubtful(b, "1016", 600, {"damageDealt": 763300}), [])      # a hero you hardly play
        self.assertEqual(baseline.doubtful(None, "1036", 600, {"damageDealt": 763300}), [])


if __name__ == "__main__":
    unittest.main()
