"""The whole-match readers behind Timestream's match page: numbers by shape, the 12-row end scoreboard, the kill feed,
fights / deaths / ults, the timeline rules, the end-screen states and the "send" switch. Synthetic pictures only."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from timestream_collector import cli, compat, contract, inbox, sample  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.cli import run_adapters  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.local_cv import board as bd, digits, feed as fd, heroart  # noqa: E402
from timestream_collector.local_cv.capture import Frame  # noqa: E402
from timestream_collector.local_cv.machine import COOLDOWN, LOCKED, Machine  # noqa: E402
from timestream_collector.local_cv.parse import NAMES, Reading  # noqa: E402
from timestream_collector.local_cv.track import MatchTracker  # noqa: E402

HEROES = [h["id"] for h in NAMES["heroes"]][:12]
PURPLE, REDDISH, LILAC = (120, 50, 60), (30, 30, 120), (230, 110, 140)      # B, G, R
WHITE, GOLD = (250, 250, 250), (20, 170, 230)
OWN = 2
STATS = [dict(kills=10 + i, deaths=i, assists=20 - i, finalHits=5 + i, damageDealt=7633 + 1111 * i, damageBlocked=804 * i,
              healingGiven=33903 - 2000 * i, accuracy=30 + i) for i in range(12)]


def number(n: int, w_units: float, bold: bool, bg, fg, s: float = 1.0, pct: bool = False) -> np.ndarray:
    """A scoreboard cell drawn with the reader's own digit shapes, s pixels per layout unit."""
    t = digits.shapes()["bold" if bold else "regular"]
    h, w = int(digits.CELL_H * digits.K), int(w_units * digits.K)
    ink = np.zeros((h, w), np.float32)
    txt = str(n)
    off, _tw = digits.layout(len(txt), pct)
    y = digits.MID - digits.TH // 2
    for ch, o in zip(txt, off):
        x = int(round(w / 2 + o - digits.TW / 2))
        ink[y:y + digits.TH, x:x + digits.TW] = np.maximum(ink[y:y + digits.TH, x:x + digits.TW], t[int(ch)])
    a = np.array(bg, np.float32) * (1 - ink[..., None]) + np.array(fg, np.float32) * ink[..., None]
    return digits.resize(a, int(round(w_units * s)), int(round(digits.CELL_H * s)))


def picture(i: int, w: int = 160, h: int = 40) -> np.ndarray:
    """A made-up "hero drawing", different per i."""
    r = np.random.default_rng(i)
    return digits.resize(r.integers(0, 255, (h // 4, w // 4, 3)).astype(np.float32), w, h)


def put(px: np.ndarray, a: np.ndarray, cx: float, cy: float, s: float) -> None:
    H, W = px.shape[:2]
    y, x = int(round(H / 2 + cy * s - a.shape[0] / 2)), int(round(W / 2 + cx * s - a.shape[1] / 2))
    px[y:y + a.shape[0], x:x + a.shape[1]] = a


def scoreboard(w: int = 1920, h: int = 1080, s: float | None = None, own: int | None = OWN) -> np.ndarray:
    s = s or min(w / 1920, h / 1080)
    px = np.full((h, w, 3), 20, np.float32)
    for i, y in enumerate(bd.ROW_Y):
        bg = LILAC if i == own else PURPLE if i < 6 else REDDISH
        put(px, np.full((int(44 * s), int(1640 * s), 3), bg, np.float32), 0, y, s)
        put(px, digits.resize(picture(i), int(160 * s), int(40 * s)), heroart.STRIP_CX, y, s)
        for f, (cx, cw) in bd.COLS.items():
            put(px, number(STATS[i][f], cw, f in bd.BOLD, bg, GOLD if i == own else WHITE, s, f == "accuracy"), cx, y, s)
    return px


def frame(px: np.ndarray, tag: int = 0) -> Frame:
    f = bd.to_frame(px)
    b = bytearray(f.bgra)
    b[0] = tag
    return Frame(bytes(b), f.width, f.height)


def art() -> heroart.HeroArt:
    a = heroart.HeroArt()
    for i, h in enumerate(HEROES):
        a.add("strip", h, picture(i))
    return a


class Digits(unittest.TestCase):
    def test_numbers_of_every_length(self):
        for n in (0, 7, 10, 33, 548, 7633, 33903, 108295):
            with self.subTest(n=n):
                self.assertEqual(digits.read_rgb(number(n, 96, False, PURPLE, WHITE), 96)[0], n)

    def test_gold_on_lilac(self):
        for n in (0, 25, 33):
            self.assertEqual(digits.read_rgb(number(n, 44, True, LILAC, GOLD), 44, "bold", nmax=3)[0], n)

    def test_nothing_there_is_none_not_zero(self):
        self.assertIsNone(digits.read_rgb(np.full((30, 96, 3), 90, np.float32), 96)[0])
        noise = np.random.default_rng(1).integers(0, 255, (30, 96, 3)).astype(np.float32)
        self.assertIsNone(digits.read_rgb(noise, 96)[0])


class Scoreboard(unittest.TestCase):
    def check(self, f: Frame):
        b = bd.read_board(f, art())
        self.assertIsNotNone(b)
        self.assertEqual(b.own, OWN)
        for i, r in enumerate(b.rows):
            self.assertEqual((r.stats, r.hero_id, r.team), (STATS[i], HEROES[i], 0 if i < 6 else 1), f"row {i}")

    def test_all_twelve_rows(self):
        self.check(frame(scoreboard()))

    def test_16_10_window_in_both_sizes(self):
        """1680x1050: sized by the window's height when it first comes up, by its width after the splash."""
        self.check(frame(scoreboard(1680, 1050, 1050 / 1080)))
        self.check(frame(scoreboard(1680, 1050, 1680 / 1920)))

    def test_own_row_alone(self):
        i, r = bd.read_own(frame(scoreboard(1680, 1050, 1050 / 1080)), art())
        self.assertEqual((i, r.stats, r.hero_id), (OWN, STATS[OWN], HEROES[OWN]))

    def test_not_a_scoreboard(self):
        self.assertIsNone(bd.read_board(frame(np.full((1080, 1920, 3), 60, np.float32)), art()))

    def test_unlabelled_hero_is_unknown(self):
        a = heroart.HeroArt()
        a.add("strip", HEROES[0], picture(0))
        self.assertEqual([r.hero_id for r in bd.read_board(frame(scoreboard()), a).rows], [HEROES[0]] + [None] * 11)

    def test_mvp_and_svp_stand_beside_their_rows(self):
        def marked(*rows):
            px = scoreboard()
            for i in rows:
                y, x = int(540 + bd.ROW_Y[i]), 960 + bd.STAR_CX
                px[y - 14:y + 14, x - 30:x + 5] = 235
            return bd.read_board(frame(px), art())
        b = marked(OWN, 8)
        self.assertEqual([i for i, r in enumerate(b.rows) if r.star], [OWN, 8])
        self.assertEqual([r.star for r in bd.merge([b, b, marked()]).rows].count(True), 2)
        self.assertEqual([i for i, r in enumerate(marked().rows) if r.star], [])
        self.assertEqual([i for i, r in enumerate(marked(1, 2, 8).rows) if r.star], [8])          # two on one team: neither
        for result, mine, theirs in (("win", "MVP", "SVP"), ("loss", "SVP", "MVP"), ("draw", None, None)):
            rows = bd.lobby(b, None, result)
            self.assertEqual((rows[OWN].get("award"), rows[8].get("award"), sum("award" in r for r in rows)), (mine, theirs, 2 if mine else 0))

    def test_the_score_of_a_best_of_three(self):
        s = lambda n, result="win", kind="Domination", seen=0: bd.match_score(None, 0, 600, kind, result, [{}] * n, seen)   # noqa: E731
        self.assertEqual((s(2), s(3), s(2, "loss"), s(3, "loss")), ("2-0", "2-1", "0-2", "1-2"))
        self.assertEqual((s(1), s(3, kind="Convoy"), s(2, seen=200), s(3, seen=200), s(2, "draw")), (None, None, None, "2-1", None))

    def test_a_close_skin_needs_a_clear_lead(self):
        """Tonight's God Quarry: Cloak & Dagger 0.54 and the next 0.29. A look that is only half alike counts when nobody else comes near."""
        pick = heroart.HeroArt._pick
        self.assertEqual(pick([(0.42, "a"), (0.17, "b")], heroart.MIN_STRIP)[0], "a")
        self.assertIsNone(pick([(0.42, "a"), (0.30, "b")], heroart.MIN_STRIP)[0])
        self.assertIsNone(pick([(0.38, "a"), (0.10, "b")], heroart.MIN_STRIP)[0])
        self.assertIsNone(pick([(0.55, "a"), (0.45, "b")], heroart.MIN_STRIP)[0])

    def test_all_frames_together_name_a_row_no_single_frame_could(self):
        from types import SimpleNamespace
        from timestream_collector.adapters.local_cv import LocalCV
        one = full_board()
        for r in one.rows:
            r.hero_id, r.hero_conf = None, 0.0
        end = SimpleNamespace(boards=[one, one])
        self.assertEqual([r.hero_id for r in LocalCV._board(end, art()).rows], HEROES)
        self.assertEqual([r.hero_id for r in LocalCV._board(end).rows], [None] * 12)

    def test_frames_vote_and_a_tie_is_left_out(self):
        def one(kills):
            b = bd.Board([bd.Row(0 if i < 6 else 1) for i in range(12)], 0)
            b.rows[0].stats, b.rows[0].conf = {"kills": kills}, {"kills": 0.9}
            return b
        self.assertEqual(bd.merge([one(25), one(25), one(75)]).rows[0].stats, {"kills": 25})
        self.assertEqual(bd.merge([one(25), one(75)]).rows[0].stats, {})

    def test_match_id_without_the_player_id(self):
        line = "UID: 1234567890 | 5513594_1791827087_1317113_11001_12"
        self.assertEqual(bd.parse_match_id(line, 1791827600), "5513594_1791827087_1317113_11001_12")
        self.assertIsNone(bd.parse_match_id(line, 1791827600 + 200000))      # an old one, or a misread digit


def crop(i: int) -> np.ndarray:
    """Hero i's picture as the kill feed cuts it: the window of its scoreboard strip."""
    half = digits.resize(picture(i), heroart.STRIP_W, heroart.STRIP_H)
    c = np.full((fd.CROP_H, fd.CROP_W, 3), 60, np.float32)
    x = fd.WIN_X - heroart.FEED_IN_STRIP
    c[fd.WIN_Y:fd.WIN_Y + heroart.STRIP_H, max(0, x):] = half[:, max(0, -x):max(0, -x) + fd.CROP_W - max(0, x)]
    return c


def kill(t: float, by: int, of: int, mine: str | None = None) -> fd.Kill:
    """Row numbers of the scoreboard (0-5 yours, 6-11 theirs)."""
    team = lambda i: "ally" if i < 6 else "enemy"   # noqa: E731
    return fd.Kill(t, t + 4, fd.Row(50, team(by), team(of), crop(by), crop(of), f"PLAYER{by}X", f"PLAYER{of}X", mine),
                   HEROES[by], HEROES[of], 0.9, 0.9, 5)


def full_board() -> bd.Board:
    b = bd.Board([bd.Row(0 if i < 6 else 1, i == OWN, HEROES[i], 0.9, dict(STATS[i]), {},
                         digits.resize(picture(i), heroart.STRIP_W, heroart.STRIP_H)) for i in range(12)], OWN)
    return b


class KillFeed(unittest.TestCase):
    def test_a_row_seen_twice_is_one_kill(self):
        k = fd.KillFeed(art())
        r = kill(0, 0, 7).row
        self.assertEqual(len(k.feed(10, [r])), 1)
        self.assertEqual(len(k.feed(11, [copy.deepcopy(r)])), 0)
        self.assertEqual((k.kills[0].by_hero, k.kills[0].of_hero, k.kills[0].seen), (HEROES[0], HEROES[7], 2))

    def test_same_victim_later_is_a_new_kill(self):
        k = fd.KillFeed(art())
        k.feed(10, [kill(0, 0, 7).row])
        k.feed(40, [kill(0, 1, 7).row])
        self.assertEqual(len(k.kills), 2)

    def test_ties_kills_to_scoreboard_rows(self):
        k = fd.KillFeed(art())
        k.kills = [kill(10, 0, 7), kill(20, 9, OWN)]
        self.assertEqual(k.link(full_board()), [(0, 7), (9, OWN)])

    def test_unlabelled_heroes_tie_by_picture(self):
        k = fd.KillFeed(None)
        q = kill(10, 0, 7)
        q.by_hero = q.of_hero = None
        k.kills = [q]
        self.assertEqual(k.link(full_board()), [(0, 7)])

    def test_a_row_read_for_the_wrong_team_counts_once(self):
        """2026-12-23: one look at a row gave it to the other team, and the same death was listed on both sides."""
        b = full_board()
        real = kill(100, 9, 1)                                 # theirs kills yours
        ghost = kill(103, 3, 7)                                # the same row, sides swapped: row 1's hero dies as one of theirs
        ghost.by_hero, ghost.of_hero = real.by_hero, real.of_hero
        self.assertEqual([k for k, _a, _b in fd.one_side([(real, 9, 1), (ghost, -1, -1)], b)], [real])
        self.assertEqual([k for k, _a, _b in fd.one_side([(ghost, -1, -1), (real, 9, 1)], b)], [real])       # wrong first, right after
        ghost.t = 112                                          # that row is long gone: something else
        self.assertEqual(len(fd.one_side([(real, 9, 1), (ghost, -1, -1)], b)), 2)

    def test_the_same_hero_on_both_teams_may_die_twice(self):
        """Only the scoreboard can tell a double from two real deaths there: one death more than it counts is a double."""
        b = full_board()
        b.rows[7].hero_id = HEROES[1]
        first, second = kill(100, 9, 1), kill(102, 0, 7)
        second.of_hero, second.by_hero = HEROES[1], None
        both = [(first, 9, 1), (second, -1, 7)]
        self.assertEqual(len(fd.one_side(both, b)), 2)         # their team died more often than that
        for i in range(6, 12):
            b.rows[i].stats["deaths"] = 0
        self.assertEqual([k for k, _a, _b in fd.one_side(both, b)], [first])
        b.rows[8].stats.pop("deaths")                          # a number nobody read proves nothing
        self.assertEqual(len(fd.one_side(both, b)), 2)
        self.assertEqual(len(fd.one_side(both, None)), 2)

    def test_too_many_kills_alone_drops_nothing(self):
        b = full_board()
        for r in b.rows:
            r.stats["deaths"] = 0
        ks = [(kill(100, 0, 7), 0, 7), (kill(101, 9, 1), 9, 1)]      # more than the scoreboard has, but no two are the same row
        self.assertEqual(fd.one_side(ks, b), ks)


class Tracker(unittest.TestCase):
    """The match starts at 1000 and lasts 600 s."""

    def run_match(self, kills=(), ready=(), charge=(), start=1000.0):
        t = MatchTracker("", None, art())
        t.start, t.last = start, 1600.0
        t.kf.kills = list(kills)
        t.ready, t.charge = list(ready), list(charge)
        return t.finish(1600, 600, full_board(), HEROES[OWN], "win", "Convoy")

    def events(self, out, kind):
        return [(e["at"], e["data"]) for e in out["events"] if e["type"] == kind]

    def test_breaks_between_rounds_are_not_play_time(self):
        """Two breaks of 59 s: 600 s on the clock are 718 s on the wall. Your charge stands still in them."""
        charge = [(882.0 + q, 5 + q // 4) for q in range(0, 100, 4)] + [(982.0 + q, 30) for q in range(0, 60, 5)] + [(1042.0 + q, 31 + q // 5) for q in range(0, 200, 5)] \
            + [(1242.0 + q, 71) for q in range(0, 60, 5)] + [(1302.0 + q, 72 + q // 12) for q in range(0, 290, 5)]
        for many in (2, None):                                         # the match ID says so, or only seen
            t = MatchTracker("", None, art())
            t.start, t.last, t.charge = 870.0, 1600.0, list(charge)
            t.kf.kills = [kill(892, OWN, 7, "kill"), kill(975, 0, 8), kill(1060, 9, 1), kill(1240, 0, 6), kill(1590, 6, OWN)]
            out = t.finish(1600, 600, full_board(), HEROES[OWN], "win", "Domination", many)
            at = [k[0] for k in out["timeline"]["kl"]]
            self.assertEqual(len(at), 5, many)                         # nothing of round 1 is lost
            for got, want in zip(at, (10, 93, 119, 299, 590)):
                self.assertAlmostEqual(got, want, delta=6)
            self.assertEqual((len(out["timeline"]["rounds"]), out["timeline"]["rounds"][-1]["w"]), (3, 1))
            self.assertEqual((out["timeline"]["seen"]["from"], out["timeline"]["seen"]["to"]), (0.0, 600))
            self.assertEqual(at, sorted(at))
        t = MatchTracker("", None, art())
        t.start, t.last, t.charge = 1000.0, 1600.0, [(1000.0 + q, 1 + q // 7) for q in range(0, 600, 5)]
        t.kf.kills = [kill(1100, OWN, 7, "kill")]
        self.assertEqual(t.finish(1600, 600, full_board(), HEROES[OWN], "win", "Convoy")["timeline"]["kl"][0][0], 100.0)     # no break: nothing moves

    def test_the_ult_number_at_both_sizes(self):
        """The number is a tenth taller on a 16:9 screen; read at the other size every 8 was a 6 and 10 was 11."""
        from timestream_collector.local_cv import digits
        for k in digits.ULT_K:
            for n in (8, 10, 18, 28, 60, 68, 80, 83, 86, 88, 98, 47):
                w, h = int(140 * k), int(64 * k)
                big = np.zeros((h, w), np.float32)
                x = w // 2 - 18 * len(str(n))
                for c in str(n):
                    big[h // 2 - 30:h // 2 + 30, x:x + 30] = np.maximum(big[h // 2 - 30:h // 2 + 30, x:x + 30], digits.shapes()["clock"][int(c)])
                    x += 36
                px = digits.resize(np.dstack([big * 255] * 3), 140, 64)
                self.assertEqual(digits.read_percent(px, 140, 64)[0], n, (k, n))

    def test_fights_deaths_and_kills(self):
        out = self.run_match([kill(1100, OWN, 7, "kill"), kill(1103, 0, 8), kill(1110, 9, 1),        # 2-1: even
                              kill(1200, 6, OWN), kill(1204, 7, 3), kill(1300, 0, 6)])               # 0-2: lost; one alone: no fight
        self.assertEqual(self.events(out, "kill"), [(100.0, {"victimHeroId": HEROES[7], "byMe": True})])
        self.assertEqual(self.events(out, "fight"), [(100.0, {"end": 110.0, "result": "even", "us": 2, "them": 1, "open": 1}),
                                                     (200.0, {"end": 204.0, "result": "loss", "us": 0, "them": 2, "open": -1})])
        self.assertEqual(self.events(out, "death"), [(200.0, {"killerHeroId": HEROES[6], "cause": None, "us": 6, "them": 6, "life": 200})])

    def test_the_mvp_mark_does_not_cost_the_fights(self):
        """2026-12-24: the star on the end scoreboard put "aw" in a row, the check refused it, and a whole game's fights were dropped."""
        real = full_board

        def with_stars():
            b = real()
            b.rows[2].star = b.rows[8].star = True
            return b
        with mock.patch(__name__ + ".full_board", with_stars):
            tl = self.run_match([kill(1100, OWN, 7, "kill"), kill(1103, 0, 8)])["timeline"]
        self.assertEqual(sorted(r["aw"] for r in tl["lob"] if "aw" in r), ["MVP", "SVP"])
        contract.check_timeline(tl)

    def test_timeline_validates_and_adds_up(self):
        out = self.run_match([kill(1100, OWN, 7, "kill"), kill(1103, 0, 8), kill(1200, 6, OWN)])
        tl = out["timeline"]
        contract.check_timeline(tl)
        self.assertEqual((len(tl["lob"]), sum(r["me"] for r in tl["lob"])), (12, 1))
        for t, side, a, b, by, of in tl["kl"]:           # each kill points at rows with those heroes, on opposite sides
            self.assertEqual((tl["lob"][a]["h"][0], tl["lob"][b]["h"][0]), (by, of))
            self.assertEqual((tl["lob"][a]["s"], tl["lob"][b]["s"]), (1, 0) if side == 1 else (0, 1))
        self.assertEqual(tl["ft"], [{"s": 100.0, "e": 103.0, "us": 2, "th": 0, "w": 1}])
        self.assertEqual((tl["seen"]["kills"], tl["seen"]["of"]), (3, sum(r["finalHits"] for r in STATS)))
        self.assertNotIn("PLAYER", json.dumps(out))

    def test_life_unknown_when_not_watched(self):
        out = self.run_match([kill(1200, 6, OWN)], start=1150.0)
        self.assertNotIn("life", self.events(out, "death")[0][1])

    def test_ult_used(self):
        out = self.run_match([kill(1205, 0, 7)], ready=[(1150, "ready"), (1202, "gone")],
                             charge=[(1140, 90), (1145, 96), (1210, 3), (1214, 6)])
        self.assertEqual(self.events(out, "ult"), [(150.0, {"state": "ready"}), (202.0, {"state": "used", "team": 1, "us": 6, "them": 6})])

    def test_someone_elses_ult_while_dead(self):
        """Seen in a real clip: 80 % at death, another player's full box while dead, 83 % once back."""
        out = self.run_match([kill(1200, 6, OWN)], ready=[(1202, "ready"), (1206, "gone")],
                             charge=[(1195, 79), (1198, 80), (1209, 83), (1212, 84), (1230, 97), (1232, 98), (1234, 0), (1237, 1)])
        self.assertEqual([(t, d["state"]) for t, d in self.events(out, "ult")], [(234.0, "used")])
        self.assertNotIn(100, [p for _t, p in out["timeline"]["uc"]])

    def test_dying_with_a_ready_ult_is_not_a_use(self):
        out = self.run_match([kill(1200, 6, OWN)], ready=[(1150, "ready"), (1201, "gone"), (1212, "back")], charge=[(1140, 92), (1145, 97)])
        self.assertEqual([(t, d["state"]) for t, d in self.events(out, "ult")], [(150.0, "ready")])

    def test_a_new_skin_is_named_by_the_other_picture(self):
        def learn(change, kills):
            b = full_board()
            change(b.rows[7])
            t = MatchTracker("", None, art())
            t.start, t.last, t.kf.kills = 1000.0, 1600.0, kills
            t.finish(1600, 600, b, HEROES[OWN], "win", "Convoy")
            return [(k, h) for k, h, _a in t.learned if h == HEROES[7]]

        def unnamed(r):
            r.hero_id, r.hero_conf = None, 0.0
        two = lambda: [kill(1100, OWN, 7, "kill"), kill(1200, 0, 7)]   # noqa: E731
        self.assertEqual(learn(unnamed, two()), [("strip", HEROES[7])])
        self.assertEqual(learn(unnamed, two()[:1]), [])                 # once isn't enough
        self.assertEqual(learn(lambda r: None, two()), [])              # nothing new
        swapped = two() + [kill(1300, 0, 7), kill(1400, 0, 7)]
        for k in swapped[2:]:
            k.of_hero = next(h["id"] for h in NAMES["heroes"] if h["id"] not in HEROES)     # that player swapped
        self.assertEqual(learn(unnamed, swapped), [])                   # two heroes: it could name the wrong one

    def test_learned_pictures_are_used_from_then_on(self):
        with tempfile.TemporaryDirectory() as d:
            a = LocalCV({"local_cv": {"live": {"calibration_dir": d}}}, state_dir=Path(d) / "state", frames=iter(()), ocr=None)
            strip = full_board().rows[7].strip
            self.assertIsNone(a.art.match_strip(strip)[0])
            a._learn_art([("strip", HEROES[7], strip)])
            self.assertEqual(a.art.match_strip(strip)[0], HEROES[7])
            again = LocalCV({"local_cv": {"live": {"calibration_dir": d}}}, state_dir=Path(d) / "state", frames=iter(()), ocr=None)
            self.assertEqual(again.art.match_strip(strip)[0], HEROES[7])

    def test_the_same_hero_twice_on_a_team_names_nobody(self):
        """Seen 2026-12-23: the game drew one hero for two players of a team."""
        b = full_board()
        b.rows[8].hero_id = b.rows[7].hero_id
        b = bd.no_twins(b)
        self.assertEqual([i for i, r in enumerate(b.rows) if r.twin], [7, 8])
        self.assertEqual([i for i, r in enumerate(b.rows) if not r.hero_id], [7, 8])
        c = full_board()
        c.rows[7].hero_id = c.rows[0].hero_id          # one on each team is normal
        self.assertFalse(any(r.twin for r in bd.no_twins(c).rows))

    def test_a_hero_seen_once_is_not_pinned_on_a_player(self):
        other = next(h["id"] for h in NAMES["heroes"] if h["id"] not in HEROES)

        def heroes(n):
            ks = [kill(1100 + 20 * i, 0, 7) for i in range(4)]
            for k in ks[:n]:
                k.of_hero = other
            return next(r["h"] for r in self.run_match(ks)["timeline"]["lob"] if HEROES[7] in r["h"])
        self.assertEqual((heroes(1), heroes(2)), ([HEROES[7]], [HEROES[7], other]))

    def test_no_length_no_timeline(self):
        t = MatchTracker("", None, art())
        t.start, t.last, t.kf.kills = 1000.0, 1100.0, [kill(1050, OWN, 7, "kill")]
        self.assertIsNone(t.finish(1600, None, full_board(), HEROES[OWN], "win")["timeline"])


class TimelineRules(unittest.TestCase):
    def bad(self, change):
        d = sample.make()
        change(d["timeline"])
        with self.assertRaises(contract.ContractError):
            contract.validate(d)

    def test_sample_has_one(self):
        d = sample.make()
        contract.validate(d)
        self.assertGreater(len(d["timeline"]["lob"]), 1)
        self.assertTrue(d["timeline"]["ft"])

    def test_refuses_what_does_not_belong(self):
        self.bad(lambda t: t.update(names=["Somebody"]))
        self.bad(lambda t: t["lob"][0].update(name="Somebody"))
        self.bad(lambda t: t["lob"][0].update(h=["Somebody"]))
        self.bad(lambda t: t["lob"][1].update(me=1))
        self.bad(lambda t: t["lob"][0].update(k=-1))
        self.bad(lambda t: t["lob"][0].update(aw="Somebody"))
        self.bad(lambda t: t["kl"].append([10, 1, 0, 99, "", ""]))
        self.bad(lambda t: t["kl"].append([10, 1, 0, 1, "Somebody", ""]))
        self.bad(lambda t: t["ft"].append({"s": 20, "e": 10, "w": 1, "us": 2, "th": 0}))
        self.bad(lambda t: t["uc"].append([10, 140]))
        self.bad(lambda t: t.update(v=2))


class HoldAndSkip(unittest.TestCase):
    def reading(self, **kw):
        r = Reading(is_scoreboard=True, banner=True, result="win", hero_id=HEROES[0])
        r.stats = {"kills": 1, "deaths": 2, "assists": 3}
        for k, v in kw.items():
            setattr(r, k, v)
        return r

    def test_waits_while_held(self):
        m = Machine()
        out = [m.feed(self.reading(hold=True), t) for t in range(3)]
        self.assertEqual((out, m.state), ([None] * 3, LOCKED))
        self.assertIsNotNone(m.feed(self.reading(), 3))
        self.assertEqual(m.state, COOLDOWN)

    def test_closed_while_held_sends_what_is_there(self):
        m = Machine()
        m.feed(self.reading(hold=True), 0)
        m.feed(self.reading(hold=True), 1)
        self.assertIsNotNone(m.feed(Reading(), 2))

    def test_one_held_frame_alone_is_not_enough(self):
        m = Machine()
        m.feed(self.reading(hold=True), 0)
        self.assertIsNone(m.feed(Reading(), 1))
        m = Machine()                                # unless several frames already voted for it
        m.feed(self.reading(hold=True, votes=2), 0)
        self.assertIsNotNone(m.feed(Reading(), 1))


class Ocr:
    """Words by the frame's tag; the small cut-outs (map line, match ID) have none."""

    def __init__(self, words):
        self.words = words

    def read(self, bgra, width, height):
        return self.words.get(bgra[0], []) if width == 1920 else []


class EndScreen(unittest.TestCase):
    def play(self, plan):
        """plan: frame tags. 1 = VICTORY, 2 = the scoreboard, 3 = the splash over it, 0 = nothing."""
        head = [{"t": t, "x": x, "y": 225, "w": 90, "h": 20} for t, x in (("MEDALS", 980), ("FINAL", 1150), ("HITS", 1245))]
        words = {1: [{"t": "VICTORY", "x": 100, "y": 50, "w": 300, "h": 90}], 2: head}
        brd, dark = scoreboard(), np.full((1080, 1920, 3), 20, np.float32)
        pics = {0: frame(dark, 0), 1: frame(dark, 1), 2: frame(brd, 2), 3: frame(dark, 3)}
        with tempfile.TemporaryDirectory() as tmp:
            box, state = Path(tmp) / "inbox", Path(tmp) / "state"
            clock = iter(range(1000, 9000))
            a = LocalCV({"local_cv": {"my_name": "", "cooldown_sec": 3, "live": {"enabled": True, "require_check": False}}},
                        state_dir=state, frames=iter([pics[p] for p in plan]), ocr=Ocr(words), clock=lambda: next(clock))
            a._art = art()
            led = Ledger(state)
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                for _ in plan:
                    run_adapters([a], box, compat.LEGACY, led)
            return [json.loads(p.read_text(encoding="utf-8")) for p in box.glob("*.json")]

    def test_splash_over_the_scoreboard_is_one_match(self):
        docs = self.play([0, 1, 2, 2, 3, 3, 3, 3, 2, 2] + [0] * 60)
        self.assertEqual(len(docs), 1)
        d = docs[0]
        contract.validate(d)
        self.assertEqual((d["match"]["result"], d["me"]["heroIds"][0]), ("win", HEROES[OWN]))
        self.assertEqual({k: d["me"][k] for k in STATS[OWN]}, STATS[OWN])
        self.assertEqual(len(d["lobby"]), 12)
        self.assertEqual([r["kills"] for r in d["lobby"]], [s["kills"] for s in STATS])


class SendSwitch(unittest.TestCase):
    def run_sample(self, cfg, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "c.json").write_text(json.dumps(cfg), encoding="utf-8")
            real = tmp / "timestream-inbox"
            write = inbox.write
            with mock.patch.object(inbox, "write", lambda doc, box, *a, **k: write(doc, box or real, *a, **k)), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                cli.main(["--sample", "--config", str(tmp / "c.json"), "--state", str(tmp / "state"), *[str(tmp / x) if x == "own" else x for x in extra]])
            return {n: len(list(p.glob("*.json"))) for n, p in (("inbox", real), ("held", tmp / "state" / "held"), ("own", tmp / "own"))}

    def test_off_keeps_files_here(self):
        self.assertEqual(self.run_sample({"send": False}), {"inbox": 0, "held": 1, "own": 0})

    def test_on_by_default(self):
        self.assertEqual(self.run_sample({}), {"inbox": 1, "held": 0, "own": 0})

    def test_an_explicit_inbox_wins(self):
        self.assertEqual(self.run_sample({"send": False}, "--inbox", "own"), {"inbox": 0, "held": 0, "own": 1})


def scoreboard18(own: int = 4, w: int = 1920, h: int = 1080) -> np.ndarray:
    s = min(w / 1920, h / 1080)
    px = np.full((h, w, 3), 20, np.float32)
    for i, y in enumerate(bd.ROW_Y18):
        bg = LILAC if i == own else PURPLE
        put(px, np.full((int(43 * s), int(1640 * s), 3), bg, np.float32), 0, y, s)
        put(px, digits.resize(picture(i), int(160 * s), int(40 * s)), bd.STRIP_CX18, y, s)
        for f, (cx, cw) in bd.COLS18.items():
            put(px, number(STATS[i][f], cw, f in bd.BOLD, bg, GOLD if i == own else WHITE, s, f == "accuracy"), cx, y, s)
    return px


class MatchIdLine(unittest.TestCase):
    def test_underscores_are_painted_over_and_digits_kept(self):
        s, a = 4 / 3, np.full((32, 60, 3), 40, np.uint8)
        a[15:28, 5:10] = a[15:28, 30:35] = 220        # two digits
        a[27:30, 14:24] = 220                         # the underscore between them
        b = bd.no_underscores(a, s)
        self.assertGreater(b.shape[0], 50)            # room above and below
        self.assertTrue((b[:, 14:24] == 40).all())
        self.assertTrue((b[13 + 15:13 + 28, 5:10] == 220).all() and (b[13 + 15:13 + 28, 30:35] == 220).all())


class Board18Tests(unittest.TestCase):
    def test_own_row(self):
        for size in ((1920, 1080), (1280, 720), (1680, 1050)):
            for own in (0, 4, 11):
                i, r = bd.read_own18(frame(scoreboard18(own, *size)))
                self.assertEqual((i, r.stats), (own, STATS[own]), size)

    def test_not_in_view_and_not_the_6v6_board(self):
        self.assertEqual(bd.read_own18(frame(scoreboard18(own=99))), (None, None))
        self.assertEqual(bd.read_own18(frame(scoreboard()))[0], None)

    def test_mode_words(self):
        from timestream_collector.local_cv.parse import is_18v18
        for t in ("BOUNTY ANNIHILATION (18 VS. 18)", "BOUNTY ANNIHILATION '1B VS. 18)", "18v18"):
            self.assertTrue(is_18v18(t), t)
        for t in ("118 vs 181", "18 vs 1", "CONVOY 00:18:18", ""):
            self.assertFalse(is_18v18(t), t)

    def test_map_after_the_last_dash(self):
        self.assertEqual(bd.map_name("K'UN-LUN-SHENLOONG ARENA"), "Shenloong Arena")


if __name__ == "__main__":
    unittest.main()
