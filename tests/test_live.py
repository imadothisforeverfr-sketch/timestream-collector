"""2.0.2 contract parts: proficiency rows, fight / kill / death events, killMatrix retired, and local_cv's
in-match reader (kill feed, ult ring, minimap, proficiency screen). Synthetic frames only. Standard library only."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from timestream_collector import compat, contract, sample  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.adapters.manual_import import ManualImport  # noqa: E402
from timestream_collector.cli import run_adapters  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.local_cv import live  # noqa: E402
from timestream_collector.local_cv.capture import Frame  # noqa: E402

ME = "FixtureMe"
W, H = 1920, 1080
FIX = Path(__file__).parent / "fixtures"
C = live.DEFAULTS


class Canvas:
    def __init__(self, w=W, h=H, tag=0):
        self.w, self.h = w, h
        self.buf = bytearray(w * h * 4)
        self.buf[0] = tag

    def box(self, x0, y0, x1, y1, rgb):
        px = bytes((rgb[2], rgb[1], rgb[0], 255))
        for y in range(max(0, int(y0)), min(self.h, int(y1))):
            a = (y * self.w + max(0, int(x0))) * 4
            n = max(0, min(self.w, int(x1)) - max(0, int(x0)))
            self.buf[a:a + n * 4] = px * n

    def ult(self, lit=True):
        cx, cy, r = C["ult_ring"][0] * self.w, C["ult_ring"][1] * self.h, C["ult_ring"][2] * self.h
        self.box(cx - r - 3, cy - r - 3, cx + r + 4, cy + r + 4, (250, 250, 250) if lit else (40, 40, 40))
        self.box(cx - r * 0.6, cy - r * 0.6, cx + r * 0.6, cy + r * 0.6, (0, 0, 0))   # a ring, not a disc

    def arrow(self, fx, fy):
        x0, y0, x1, y1 = live.roi_box(C["minimap_roi"], self.w, self.h)
        x, y = x0 + fx * (x1 - x0), y0 + fy * (y1 - y0)
        self.box(x - 4, y - 4, x + 4, y + 4, C["arrow_rgb"])

    def frame(self) -> Frame:
        return Frame(bytes(self.buf), self.w, self.h)


def word(t, x, y, w, h=20):
    return {"t": t, "x": x, "y": y, "w": w, "h": h}


def feed_row(left, right, y, canvas=None, side=None):
    """A kill-feed row in frame pixels: [portrait] left name   [icon]   [portrait] right name."""
    ws = [word(left, 1450, y, 140), word(right, 1700, y, 140)]
    if canvas is not None and side:
        canvas.box(1450 - 40, y - 6, 1840, y + 26, C["ally_rgb"] if side == "ally" else C["enemy_rgb"])
    return ws


def portrait_box(y, gx=1700, h=20):
    return (int(gx - h * 1.9), int(y - h * 0.45), int(gx - h * 0.2), int(y + h + h * 0.45))


def all_keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from all_keys(v)
    elif isinstance(o, list):
        for v in o:
            yield from all_keys(v)


# --------------------------------------------------------------------------- contract.py
class Contract202(unittest.TestCase):
    def doc(self, **kw):
        d = sample.make()
        d.update(kw)
        return d

    def test_sample_uses_every_new_field_and_validates(self):
        d = sample.make()
        contract.validate(d)
        contract.validate(compat.apply(d, compat.profile({"contract": {"profile": "confirmed"}})),
                          modes=contract.CONFIRMED_MODES, kinds=contract.CONFIRMED_KINDS)
        types = {e["type"] for e in d["events"]}
        self.assertLessEqual({"kill", "death", "fight", "ult"}, types)
        self.assertTrue(any(e.get("pos", {}).get("space") == "minimap" for e in d["events"]))
        self.assertTrue(any(contract.is_hero_id(e["data"].get("victimHeroId")) for e in d["events"] if e["type"] == "kill"))
        self.assertTrue(any(contract.is_hero_id(e["data"].get("killerHeroId")) for e in d["events"] if e["type"] == "death"))
        self.assertEqual(d["proficiency"], [{"heroId": "1036", "level": 12, "points": 340, "pointsToNext": 60}])
        self.assertIn("sample", d["source"]["name"])
        self.assertNotIn("killMatrix", d["me"])

    def test_proficiency_rows_skip_never_reject(self):
        rows, skipped = contract.clean_proficiency([
            {"heroId": "1036", "level": 12, "points": 340, "pointsToNext": 60},
            {"heroId": "10", "level": 3}, {"heroId": "1048", "level": 0}, {"heroId": "1061", "level": 4, "points": -1},
            {"heroId": "1011", "level": 2.5}, "junk", {"heroId": "1029", "level": 7, "pointsToNext": -5}])
        self.assertEqual(skipped, 5)   # the same four Timestream's self-test skips, plus a non-whole level and a non-object
        self.assertEqual(rows[1], {"heroId": "1029", "level": 7, "points": None, "pointsToNext": None})
        d = contract.build(source_name="selftest", source_kind="other", ended_at=datetime.now().astimezone(),
                           mode="Quick Play", result="win", hero_ids=["1036"], proficiency=[{"heroId": "x", "level": 1}])
        self.assertNotIn("proficiency", d)   # nothing good left: the key stays out
        contract.validate(d)

    def test_proficiency_extra_keys_refused(self):
        d = self.doc(proficiency=[{"heroId": "1036", "level": 3, "name": "someone"}])
        with self.assertRaisesRegex(contract.ContractError, "proficiency"):
            contract.validate(d)

    def test_fight_event_rules(self):
        ok = contract.fight_event(10, 25, "loss")
        contract.validate(self.doc(events=[ok]))
        for bad in ({"at": 30, "type": "fight", "data": {"end": 20, "result": "win"}},
                    {"at": 30, "type": "fight", "data": {"end": 40, "result": "draw"}},
                    {"at": 30, "type": "fight", "data": {"result": "win"}}):
            with self.assertRaises(contract.ContractError, msg=bad):
                contract.validate(self.doc(events=[bad]))

    def test_kill_and_death_carry_hero_ids_only(self):
        contract.validate(self.doc(events=[contract.kill_event(5, "1011"), contract.death_event(9, "1029", "traded")]))
        self.assertIsNone(contract.kill_event(5, "Hela")["data"]["victimHeroId"])
        self.assertIsNone(contract.death_event(5, None, "made up")["data"]["cause"])
        for bad in ({"at": 5, "type": "kill", "data": {"victimHeroId": "1011", "byMe": True, "victimName": "Rival1"}},
                    {"at": 5, "type": "death", "data": {"killerHeroId": "Rival1"}},
                    {"at": 5, "type": "death", "data": {"killerHeroId": None, "killer": "Rival1"}},
                    {"at": 5, "type": "ult", "data": {"state": "charging"}}):
            with self.assertRaises(contract.ContractError, msg=bad):
                contract.validate(self.doc(events=[bad]))
        contract.validate(self.doc(events=[{"at": 5, "type": "custom", "data": {"anything": 1}}]))   # unknown types stay allowed

    def test_kill_matrix_retired(self):
        d = contract.build(source_name="selftest", source_kind="other", ended_at=datetime.now().astimezone(),
                           mode="Quick Play", result="win", hero_ids=["1036"], me={"killMatrix": {"1011": 2}})
        self.assertNotIn("killMatrix", d["me"])
        d["me"]["killMatrix"] = {"1011": 2}
        with self.assertRaisesRegex(contract.ContractError, "kill / death events"):
            contract.validate(d)

    def test_own_source_only_fields(self):
        self.assertEqual(contract.OWN_SOURCE_ONLY, ("healingReceived", "damageBoostReceived", "abilities"))
        self.assertIs(contract.SERVER_ONLY, contract.OWN_SOURCE_ONLY)
        d = sample.make()
        for k in contract.OWN_SOURCE_ONLY:
            self.assertIsNone(d["me"][k], k)   # null, never 0
        d["me"]["healingReceived"] = 1200      # a source that really has your own value may fill it
        d["me"]["abilities"] = [{"name": "Nightfall", "uses": 9, "damage": 4100, "healing": None}]
        contract.validate(d)

    def test_manual_pass_through_drops_kill_matrix_and_bad_proficiency(self):
        d = sample.make()
        d["me"]["killMatrix"] = [{"heroId": "1011", "kills": 2}]
        d["proficiency"] = [{"heroId": "1036", "level": 12, "points": 340, "pointsToNext": 60}, {"heroId": "10", "level": 3}]
        out = ManualImport.to_doc(d)
        self.assertNotIn("killMatrix", out["me"])
        self.assertEqual(len(out["proficiency"]), 1)
        contract.validate(out)

    def test_short_import_carries_proficiency(self):
        out = ManualImport.to_doc({"endedAt": "2026-12-18T10:00:00-05:00", "mode": "Quick Play", "result": "win",
                                   "heroId": "1036", "proficiency": [{"heroId": "1036", "level": 4, "points": 10}]})
        self.assertEqual(out["proficiency"][0]["level"], 4)
        contract.validate(out)


# --------------------------------------------------------------------------- kill feed
class KillFeed(unittest.TestCase):
    def test_rows_naming_you_only(self):
        ws = feed_row(ME, "Rival1", 100) + feed_row("Rival2", ME, 140) + feed_row("Rival3", "Teammate1", 180)
        rows = live.read_feed(ws, ME)
        self.assertEqual([r.mine for r in rows], ["kill", "death", None])
        for r in rows:   # a row keeps no name, only a hash of its text
            self.assertEqual(set(vars(r)), {"sig", "mine", "side", "other_hero"})
            self.assertNotIn("Rival", json.dumps(vars(r)))

    def test_no_name_set_means_no_own_events(self):
        self.assertEqual([r.mine for r in live.read_feed(feed_row(ME, "Rival1", 100), "")], [None])

    def test_team_tint_and_portrait(self):
        cv = Canvas()
        ws = feed_row(ME, "Rival1", 100, cv, "ally") + feed_row("Rival2", "Teammate1", 160, cv, "enemy")
        # the victim's portrait: a pattern you captured once as state\portraits\1011.png
        bx = portrait_box(100)
        cv.box(bx[0], bx[1], (bx[0] + bx[2]) / 2, bx[3], (250, 250, 250))
        cv.box((bx[0] + bx[2]) / 2, bx[1], bx[2], bx[3], (10, 10, 10))
        f = cv.frame()
        pm = live.PortraitMatcher()
        pm.add("1011", f, bx)
        rows = live.read_feed(ws, ME, f, portraits=pm)
        self.assertEqual([(r.mine, r.side, r.other_hero) for r in rows], [("kill", "ally", "1011"), (None, "enemy", None)])
        self.assertIsNone(live.read_feed(ws, ME, f, portraits=live.PortraitMatcher())[0].other_hero)   # no templates


# --------------------------------------------------------------------------- tracker
class Tracker(unittest.TestCase):
    def test_same_row_on_screen_counts_once(self):
        t = live.LiveTracker(ME)
        for s in (10, 11, 12, 13):
            t.feed(s, None, feed_row(ME, "Rival1", 100))
        t.feed(30, None, feed_row(ME, "Rival1", 100))          # the same pair again later: a new kill
        ev = t.events()
        self.assertEqual([(e["at"], e["type"]) for e in ev], [(0.0, "kill"), (20.0, "kill")])

    def test_ult_ready_then_used(self):
        t = live.LiveTracker(ME)
        for s, lit in ((0, False), (2, True), (4, True), (6, True), (8, False), (10, False)):
            cv = Canvas()
            cv.ult(lit)
            t.feed(s, cv.frame())
        ult = [(e["at"], e["data"]["state"]) for e in t.events() if e["type"] == "ult"]
        self.assertEqual(ult, [(4.0, "ready"), (8.0, "used")])

    def test_one_lit_frame_is_not_ready(self):
        t = live.LiveTracker(ME)
        for s, lit in ((0, True), (2, False)):
            cv = Canvas()
            cv.ult(lit)
            t.feed(s, cv.frame())
        self.assertEqual(t.events(), [])

    def test_minimap_position_on_events(self):
        t = live.LiveTracker(ME)
        for s, (fx, fy) in enumerate([(0.2, 0.3), (0.25, 0.35), (0.7, 0.8)]):
            cv = Canvas()
            cv.arrow(fx, fy)
            t.feed(s * 2, cv.frame(), feed_row(ME, "Rival1", 100) if s == 2 else None)
        (kill,) = [e for e in t.events() if e["type"] == "kill"]
        self.assertEqual(kill["pos"]["space"], "minimap")
        self.assertAlmostEqual(kill["pos"]["x"], 0.7, delta=0.03)
        self.assertAlmostEqual(kill["pos"]["y"], 0.8, delta=0.03)

    def test_minimap_that_follows_you_sends_no_positions(self):
        t = live.LiveTracker(ME)
        for s in range(4):
            cv = Canvas()
            cv.arrow(0.5, 0.5)
            t.feed(s, cv.frame(), feed_row(ME, "Rival1", 100) if s == 3 else None)
        self.assertNotIn("pos", t.events()[0])

    def test_fights_from_team_tints(self):
        t = live.LiveTracker(ME)
        plan = [(30, "Rival1", "ally"), (32, "Rival2", "ally"), (35, "Rival3", "enemy"),   # 2-1: won
                (80, "Rival4", "enemy"), (83, "Rival5", "enemy"),                          # 0-2: lost
                (150, "Rival6", "ally"), (152, "Rival7", "enemy")]                         # 1-1: no result, no event
        for s, victim, side in plan:
            t.feed(s, _tinted(side), feed_row("Somebody", victim, 100))
        fights = [(e["at"], e["data"]["end"], e["data"]["result"]) for e in t.events() if e["type"] == "fight"]
        self.assertEqual(fights, [(0.0, 5.0, "win"), (50.0, 53.0, "loss")])

    def test_at_counts_from_match_start(self):
        t = live.LiveTracker(ME)
        t.feed(1000, None, feed_row(ME, "Rival1", 100))
        self.assertEqual(t.events(end=1300, duration=600)[0]["at"], 300.0)   # started at 700
        self.assertEqual(t.events()[0]["at"], 0.0)                           # no duration: from the first frame

    def test_events_validate(self):
        t = live.LiveTracker(ME)
        t.feed(5, None, feed_row(ME, "Rival1", 100))
        t.feed(9, None, feed_row("Rival2", ME, 100))
        d = sample.make()
        d["events"] = t.events()
        contract.validate(d)
        self.assertEqual([e["type"] for e in d["events"]], ["kill", "death"])


_TINT_CACHE: dict = {}


def _tinted(side):
    if side not in _TINT_CACHE:
        cv = Canvas()
        feed_row("Somebody", "x", 100, cv, side)
        _TINT_CACHE[side] = cv.frame()
    return _TINT_CACHE[side]


# --------------------------------------------------------------------------- proficiency screen
class ProficiencyScreen(unittest.TestCase):
    WORDS = [word("HELA", 100, 100, 80), word("PROFICIENCY", 200, 100, 160), word("LV", 100, 200, 30), word("12", 135, 200, 30),
             word("1,153", 100, 300, 60), word("/", 165, 300, 10), word("1,600", 180, 300, 60), word("3/5", 400, 400, 40)]

    def test_reads_level_and_points(self):
        self.assertEqual(live.parse_proficiency(self.WORDS), [{"heroId": "1024", "level": 12, "points": 1153, "pointsToNext": 447}])

    def test_level_xp_filters_other_fractions(self):
        rows = live.parse_proficiency(self.WORDS, level_xp=[240, 400])
        self.assertEqual((rows[0]["points"], rows[0]["pointsToNext"]), (None, None))   # 1,600 isn't a tier's points

    def test_not_the_proficiency_screen(self):
        self.assertEqual(live.parse_proficiency([w for w in self.WORDS if w["t"] != "PROFICIENCY"]), [])

    def test_tracker_keeps_newest_per_hero(self):
        t = live.LiveTracker(ME)
        t.add_proficiency(self.WORDS)
        t.add_proficiency([*self.WORDS[:3], word("13", 135, 200, 30)])
        self.assertEqual([r["level"] for r in t.take_proficiency()], [13])
        self.assertEqual(t.take_proficiency(), [])


# --------------------------------------------------------------------------- the adapter, end to end
class Words:
    def __init__(self, by_tag):
        self.by_tag = by_tag

    def read(self, bgra, width, height):
        return self.by_tag[bgra[0]]


class AdapterLive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.box, self.state = Path(self.tmp.name) / "inbox", Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_match_file_carries_events_and_proficiency(self):
        score = json.loads((FIX / "scoreboard_qp_1080p.json").read_text(encoding="utf-8"))["words"]
        prof = ProficiencyScreen.WORDS
        frames, tags = [], {}

        def add(tag, words, lit=False, arrow=None):
            cv = Canvas(tag=tag)
            cv.ult(lit)
            if arrow:
                cv.arrow(*arrow)
            frames.append(cv.frame())
            tags[tag] = words

        add(1, prof)                                                   # proficiency screen before the match
        add(2, [], arrow=(0.2, 0.2))
        add(3, feed_row(ME, "Rival1", 100), lit=True, arrow=(0.3, 0.3))
        add(4, feed_row(ME, "Rival1", 100), lit=True, arrow=(0.35, 0.3))
        add(5, feed_row("Rival2", ME, 140), arrow=(0.6, 0.7))
        add(6, score)
        add(7, score)
        clock = iter(range(100, 200, 2))
        cfg = {"local_cv": {"my_name": ME, "clear_frames": 2, "cooldown_sec": 3, "live": {"enabled": True}}}
        a = LocalCV(cfg, state_dir=self.state, frames=iter(frames), ocr=Words(tags), clock=lambda: next(clock))
        led = Ledger(self.state)
        sent = sum(run_adapters([a], self.box, compat.LEGACY, led) for _ in range(len(frames)))
        self.assertEqual(sent, 1)
        (doc,) = [json.loads(p.read_text(encoding="utf-8")) for p in self.box.glob("*.json")]
        contract.validate(doc)
        types = [(e["type"], (e.get("data") or {}).get("state")) for e in doc["events"]]
        self.assertEqual(types, [("kill", None), ("ult", "ready"), ("death", None), ("ult", "used")])
        kill = doc["events"][0]
        self.assertEqual(kill["pos"]["space"], "minimap")
        self.assertEqual(doc["proficiency"], [{"heroId": "1024", "level": 12, "points": 1153, "pointsToNext": 447}])
        # the scoreboard says 12:41 and the match ended at t=112: the match started at 112 - 761
        self.assertEqual(kill["at"], 104 - (112 - 761))
        text = json.dumps(doc)
        for name in (ME, "Rival", "Teammate"):
            self.assertNotIn(name, text)
        self.assertFalse({"uid", "playerId", "player_id", "killMatrix"} & set(all_keys(doc)))
        self.assertEqual(list(self.box.glob("*.tmp")), [])

    def test_live_off_by_default(self):
        a = LocalCV({"local_cv": {"my_name": ME}}, state_dir=self.state, frames=iter([]), ocr=Words({}))
        self.assertIsNone(a.tracker)


if __name__ == "__main__":
    unittest.main()
