"""local_cv, 18v18, compat profiles, UID rules and the CLI paths. Standard library only.
Windows-OCR tests run only where the winrt packages are installed (.venv)."""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

from make_fixtures import FIXTURES, words  # noqa: E402
from timestream_collector import compat, contract, inbox, sample  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.adapters.manual_import import ManualImport  # noqa: E402
from timestream_collector.cli import main, run_adapters  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.local_cv import machine as M  # noqa: E402
from timestream_collector.local_cv.capture import Frame  # noqa: E402
from timestream_collector.local_cv.parse import Reading, parse, result_from_strip  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
ME = "FixtureMe"
PATHLIKE = re.compile(r"[A-Za-z]:\\|\\Users\\|/Users/|/home/|AppData", re.I)


def fx(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def read(name, **kw):
    f = fx(name)
    return parse(f["words"], f["width"], f["height"], my_name=kw.pop("my_name", ME), **kw)


def all_keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from all_keys(v)
    elif isinstance(o, list):
        for v in o:
            yield from all_keys(v)


class FakeOcr:
    """Returns a fixture's words for each frame; the frame's first byte picks the fixture."""
    def __init__(self, names):
        self.names = names

    def read(self, bgra, width, height):
        n = self.names[bgra[0]]
        return fx(n)["words"] if n else []   # None: a frame with no text (the scoreboard is gone)


def frame(i, strip=(128, 128, 128)):
    w, h = 64, 40
    buf = bytearray(w * h * 4)
    buf[0] = i
    for fy in (0.13, 0.20, 0.27):   # paint the result strip pixels (BGRA)
        p = (int(h * fy) * w + int(w * 0.013)) * 4
        buf[p:p + 3] = bytes((strip[2], strip[1], strip[0]))
    return Frame(bytes(buf), w, h)


def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- parsing
class ParseFixtures(unittest.TestCase):
    def test_quick_play(self):
        r = read("scoreboard_qp_1080p")
        self.assertTrue(r.is_scoreboard)
        self.assertEqual((r.result, r.mode_text, r.map, r.duration_sec, r.hero_id, r.role),
                         ("win", "Quick Play", "Yggdrasill Path", 761, "1024", "Duelist"))
        self.assertEqual(r.stats, {"kills": 18, "deaths": 4, "assists": 9, "damageDealt": 24512,
                                   "healingGiven": 3210, "finalHits": 3, "damageBlocked": 0})
        self.assertEqual(r.missing(), [])

    def test_18v18(self):
        r = read("scoreboard_18v18")
        self.assertEqual((r.mode_text, r.result, r.map), ("18v18", "loss", "Celestial Husk"))

    def test_ocr_digit_slips_are_repaired_with_lower_confidence(self):
        r = read("scoreboard_ocr_slips")
        self.assertEqual((r.stats["kills"], r.stats["damageDealt"], r.stats["healingGiven"], r.stats["damageBlocked"]), (18, 24500, 3210, 0))
        self.assertLess(r.confidence["kills"], read("scoreboard_qp_1080p").confidence["kills"])

    def test_no_header_falls_back_to_column_order(self):
        r = read("scoreboard_competitive_no_header", strip_rgb=(210, 170, 60))
        self.assertEqual((r.stats["damageDealt"], r.stats["damageBlocked"], r.stats["healingGiven"]), (24512, 3210, 0))   # the game's order
        self.assertEqual(r.confidence["damageDealt"], 0.5)
        self.assertEqual((r.result, r.confidence["result"]), ("win", 0.7))   # from the gold strip

    def test_partial_reads(self):
        self.assertEqual(read("scoreboard_no_hero_text").missing(), ["hero"])
        self.assertEqual(read("scoreboard_no_hero_text", default_hero="1036").hero_id, "1036")
        self.assertEqual(read("scoreboard_me_missing").missing(), ["hero", "your row"])
        self.assertIn("my_name", read("scoreboard_qp_1080p", my_name="").note)
        b = read("banner_only")
        self.assertTrue(b.banner and not b.is_scoreboard)
        self.assertFalse(read("not_scoreboard").is_scoreboard)

    def test_dpi_and_resolution_scaling_give_the_same_reading(self):
        base = read("scoreboard_qp_1080p")
        for w, h in ((1280, 720), (2400, 1350), (2880, 1620), (3840, 2160), (2560, 1080)):
            with self.subTest(f"{w}x{h}"):
                f = words(w, h)
                r = parse(f["words"], w, h, my_name=ME)
                self.assertEqual((r.stats, r.result, r.hero_id, r.mode_text), (base.stats, base.result, base.hero_id, base.mode_text))

    def test_result_strip_roi(self):
        self.assertEqual(result_from_strip((215, 170, 60)), "win")
        self.assertEqual(result_from_strip((40, 90, 200)), "loss")
        self.assertIsNone(result_from_strip((120, 120, 120)))
        self.assertEqual(frame(0, strip=(215, 170, 60)).strip_rgb(), (215, 170, 60))

    def test_fixtures_hold_no_ids_or_paths(self):
        for p in FIX.glob("*.json"):
            text = p.read_text(encoding="utf-8")
            self.assertFalse({"uid", "playerId", "player_id"} & set(all_keys(json.loads(text))), p.name)
            self.assertIsNone(PATHLIKE.search(text), p.name)


# --------------------------------------------------------------------------- state machine
class StateMachine(unittest.TestCase):
    def test_full_chain_and_single_emit(self):
        m = M.Machine(clear_frames=2, cooldown_sec=10)
        seq = [Reading(), read("banner_only"), read("scoreboard_qp_1080p"), read("scoreboard_qp_1080p"),
               read("scoreboard_qp_1080p"), read("scoreboard_qp_1080p")]
        ems = [m.feed(r, t) for t, r in enumerate(seq)]
        self.assertEqual(sum(e is not None for e in ems), 1)
        self.assertEqual(m.history, [M.BANNER, M.STABLE, M.LOCKED, M.READY, M.COOLDOWN])
        e = next(e for e in ems if e)
        self.assertTrue(e.complete)
        self.assertEqual(e.frames, 2)
        self.assertFalse(e.needs_review)
        self.assertGreaterEqual(e.confidence["overall"], 0.9)

    def test_frames_that_disagree_need_two_more(self):
        m = M.Machine()
        self.assertIsNone(m.feed(read("scoreboard_qp_1080p"), 0))
        self.assertIsNone(m.feed(read("scoreboard_ocr_slips"), 1))      # different numbers: count restarts
        self.assertIsNotNone(m.feed(read("scoreboard_ocr_slips"), 2))

    def test_cooldown_then_ready_again(self):
        m = M.Machine(clear_frames=2, cooldown_sec=5)
        sb = read("scoreboard_qp_1080p")
        m.feed(sb, 0)
        self.assertIsNotNone(m.feed(sb, 1))
        self.assertIsNone(m.feed(sb, 2))
        m.feed(Reading(), 3)
        m.feed(Reading(), 4)
        self.assertEqual(m.state, M.COOLDOWN)       # gone for 2 frames but only 3 s
        m.feed(Reading(), 7)
        self.assertEqual(m.state, M.IDLE)
        m.feed(sb, 8)
        self.assertIsNotNone(m.feed(sb, 9))

    def test_needs_review_flags(self):
        m = M.Machine()
        r = read("scoreboard_competitive_no_header", strip_rgb=(210, 170, 60))
        m.feed(r, 0)
        self.assertTrue(m.feed(r, 1).needs_review)
        m = M.Machine()
        r = read("scoreboard_no_hero_text", default_hero="1036")
        m.feed(r, 0)
        e = m.feed(r, 1)
        self.assertTrue(e.complete and e.needs_review)


# --------------------------------------------------------------------------- adapter + inbox
class LocalCVAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.box, self.state = self.root / "inbox", self.root / "state"
        self.t = 0.0

    def tearDown(self):
        self.tmp.cleanup()

    def adapter(self, names, order, **cv):
        self.t = 0.0

        def clock():
            self.t += 1
            return self.t
        cfg = {"local_cv": {"my_name": ME, "clear_frames": 2, "cooldown_sec": 3, **cv}}
        return LocalCV(cfg, state_dir=self.state, frames=iter([frame(i) for i in order]), ocr=FakeOcr(names), clock=clock)

    def run_all(self, a, polls, prof=compat.LEGACY):
        led = Ledger(self.state)
        return sum(run_adapters([a], self.box, prof, led) for _ in range(polls))

    def sent(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.box.glob("*.json"))]

    def test_quick_play_end_to_end(self):
        a = self.adapter(["banner_only", "scoreboard_qp_1080p"], [0, 1, 1, 1])
        self.assertEqual(self.run_all(a, 4), 1)
        (doc,) = self.sent()
        contract.validate(doc)
        self.assertEqual((doc["source"]["kind"], doc["source"]["method"], doc["source"]["needs_review"]), ("screen-capture", "ocr", False))
        self.assertIsInstance(doc["source"]["confidence"], float)           # the contract's 0..1 number
        self.assertGreaterEqual(doc["source"]["confidence"], 0.9)
        self.assertEqual(doc["source"]["confidenceDetail"]["frames"], 2)
        self.assertEqual((doc["match"]["mode"], doc["match"]["map"], doc["match"]["replayId"]), ("Quick Play", "Yggdrasill Path", "105764114413"))
        self.assertEqual((doc["me"]["heroIds"], doc["me"]["kills"], doc["me"]["damageBlocked"]), (["1024"], 18, 0))
        for k in contract.OWN_SOURCE_ONLY:
            self.assertIsNone(doc["me"][k], k)
        self.assertIsNone(doc["me"]["damageTaken"])   # not on this scoreboard: unknown, never 0
        self.assertNotIn("lobby", doc)
        self.assertFalse({"uid", "playerId", "player_id"} & set(all_keys(doc)))
        text = json.dumps(doc)
        self.assertIsNone(PATHLIKE.search(text))
        self.assertNotIn("Teammate", text)
        self.assertNotIn("Rival", text)
        self.assertNotIn(ME, text)                     # not even your own name
        self.assertEqual(list(self.box.glob("*.tmp")), [])

    def test_18v18_goes_in_as_other_with_mode_name(self):
        a = self.adapter(["scoreboard_18v18"], [0, 0])
        self.assertEqual(self.run_all(a, 2), 1)
        (doc,) = self.sent()
        self.assertEqual((doc["match"]["mode"], doc["match"]["modeName"], doc["match"]["result"]), ("Other", "18v18", "loss"))
        contract.validate(doc)   # the 2.0.1 validator's lists

    def test_missing_hero_makes_a_draft_not_a_file(self):
        a = self.adapter(["scoreboard_no_hero_text"], [0, 0])
        self.assertEqual(self.run_all(a, 2), 0)
        self.assertFalse(self.box.exists() and list(self.box.glob("*.json")))
        (draft,) = list((self.state / "drafts").glob("*.json"))
        d = json.loads(draft.read_text(encoding="utf-8"))
        self.assertEqual((d["_missing"], d["heroId"], d["kills"]), (["hero"], None, 7))
        d["heroId"] = "1036"   # what you'd do: fill it in, move it to imports\
        imp = self.root / "imports"
        imp.mkdir()
        (imp / "fixed.json").write_text(json.dumps(d), encoding="utf-8")
        self.assertEqual(run_adapters([ManualImport(imp)], self.box, compat.LEGACY, Ledger(self.state)), 1)

    def test_same_scoreboard_twice_is_sent_once(self):
        a = self.adapter(["scoreboard_qp_1080p", None], [0, 0, 1, 1, 1, 1, 1, 0, 0])
        self.assertEqual(self.run_all(a, 9), 1)
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(a.machine.history.count(M.READY), 2)   # read twice, second one held back by the ledger

    def test_no_game_window_stays_idle(self):
        a = LocalCV({"local_cv": {"my_name": ME}}, state_dir=self.state, frames=iter([None, None]), ocr=FakeOcr([]))
        self.assertEqual(self.run_all(a, 2), 0)
        self.assertEqual(a.machine.state, M.IDLE)

    def test_a_bad_document_goes_to_the_collectors_rejected_folder(self):
        a = self.adapter(["scoreboard_qp_1080p"], [0, 0])
        with mock.patch.object(LocalCV, "to_doc", staticmethod(lambda em, ended_at=None, **kw: {**sample.make(), "lobby": [{"team": 1, "uid": "9"}]})):
            self.assertEqual(self.run_all(a, 2), 0)
        self.assertTrue(list((self.state / "rejected").glob("*.why.txt")))
        self.assertFalse(self.box.exists() and list(self.box.glob("*")))


# --------------------------------------------------------------------------- compat profiles
class Compat(unittest.TestCase):
    def setUp(self):
        a = LocalCV({"local_cv": {"my_name": ME}}, frames=iter([frame(0), frame(0)]), ocr=FakeOcr(["scoreboard_18v18"]))
        m = M.Machine()
        r = a.read(frame(0))
        m.feed(r, 0)
        self.doc = LocalCV.to_doc(m.feed(r, 1))

    def test_legacy_is_the_default(self):
        self.assertIs(compat.profile({}), compat.LEGACY)
        d = compat.apply(self.doc, compat.LEGACY)
        self.assertEqual((d["match"]["mode"], d["source"]["kind"]), ("Other", "screen-capture"))
        contract.validate(d)

    def test_confirmed_values_are_used_only_when_listed(self):
        p = compat.profile({"contract": {"profile": "confirmed", "modes": ["18v18"], "kinds": ["ocr"]}})
        d = compat.apply(self.doc, p)
        self.assertEqual((d["match"]["mode"], d["match"]["modeName"], d["source"]["kind"]), ("18v18", "18v18", "ocr"))
        contract.validate(d, modes=p.modes, kinds=p.kinds)
        with self.assertRaises(contract.ContractError):   # a 2.0.1 validator would refuse it
            contract.validate(d)
        p2 = compat.profile({"contract": {"profile": "confirmed", "modes": ["Arcade"], "kinds": []}})
        d2 = compat.apply(self.doc, p2)
        self.assertEqual((d2["match"]["mode"], d2["source"]["kind"]), ("Other", "screen-capture"))
        contract.validate(d2)

    def test_grind_mode_name_lives_in_one_place(self):
        self.assertEqual(contract.normalize_mode("Lord farm 18 vs 18"), (contract.GRIND_MODE, contract.GRIND_MODE_NAME))
        self.assertEqual(contract.normalize_mode("18v18"), ("Other", "18v18"))
        self.assertEqual(contract.normalize_mode("Quick Match"), ("Quick Play", None))
        self.assertEqual(contract.normalize_mode("Competitive"), ("Competitive", None))
        self.assertEqual(contract.normalize_mode("Arcade"), ("Other", "Arcade"))


# --------------------------------------------------------------------------- player IDs
class OwnPlayerIds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.imp, self.box = self.root / "imports", self.root / "inbox"
        self.imp.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def drop(self, name, **extra):
        ended = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds")
        (self.imp / f"{name}.json").write_text(json.dumps({"endedAt": ended, "mode": "18v18", "result": "win", "heroId": "1036", "kills": 3, **extra}), encoding="utf-8")

    def go(self, own=""):
        return run_adapters([ManualImport(self.imp, own_uid=own)], self.box, compat.LEGACY, Ledger(self.root / "state"))

    def why(self, name):
        return (self.imp / "failed" / f"{name}.json.why.txt").read_text(encoding="utf-8")

    def test_matching_uid_is_checked_then_dropped(self):
        self.drop("a", uid="1111")
        self.assertEqual(self.go("1111"), 1)
        (p,) = self.box.glob("*.json")
        doc = json.loads(p.read_text(encoding="utf-8"))
        self.assertNotIn("uid", doc["me"])
        self.assertEqual((doc["match"]["mode"], doc["match"]["modeName"]), ("Other", "18v18"))

    def test_other_accounts_uid_is_rejected(self):
        self.drop("b", uid="2222")
        self.assertEqual(self.go("1111"), 0)
        self.assertIn("isn't your player ID", self.why("b"))

    def test_uid_without_own_uid_set_is_rejected(self):
        self.drop("c", playerId="1111")
        self.assertEqual(self.go(""), 0)
        self.assertIn("no own_uid", self.why("c"))

    def test_full_contract_file_with_lobby_uids_is_cleaned(self):
        d = sample.make()
        d["lobby"][1]["uid"] = "9"
        d["match"]["mode"] = "18 vs 18"
        (self.imp / "full.json").write_text(json.dumps(d), encoding="utf-8")
        self.assertEqual(self.go(), 1)
        doc = json.loads(next(self.box.glob("*.json")).read_text(encoding="utf-8"))
        self.assertFalse({"uid"} & set(all_keys(doc)))
        self.assertEqual(doc["match"]["modeName"], "18v18")

    def test_duplicate_match_id_is_suppressed(self):
        self.drop("d1", matchId="M-1")
        self.drop("d2", matchId="M-1")
        self.assertEqual(self.go(), 1)
        self.assertIn("already sent", self.why("d2"))


# --------------------------------------------------------------------------- CLI
class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.box, self.state = self.root / "inbox", self.root / "state"
        self.cfg = self.root / "collector.json"
        self.cfg.write_text("{}", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def common(self):
        return ["--inbox", str(self.box), "--state", str(self.state), "--config", str(self.cfg)]

    def test_sample_status_once_watch(self):
        self.assertEqual(cli("--sample", *self.common())[0], 0)
        code, out, _ = cli("--status", *self.common())
        st = json.loads(out)
        self.assertEqual((code, len(st["waiting"]), st["done"], st["rejected"], st["tmp_leftovers"]), (0, 1, [], [], []))
        self.assertEqual(st["collector_drafts"], [])
        imp = self.root / "imports"
        imp.mkdir()
        with mock.patch("timestream_collector.cli.REGISTRY", {"manual_import": lambda **_: ManualImport(imp)}), \
                mock.patch("timestream_collector.auto.only_one", return_value=True):     # your own collector may be running
            self.assertEqual(cli("--once", *self.common())[1].strip(), "0 file(s) sent")
            code, out, _ = cli("--watch", "--adapter", "manual_import", "--interval", "0", "--max-polls", "2", *self.common())
        self.assertEqual(code, 0)
        self.assertIn("watching with manual_import", out)

    def test_bad_config_fails_clearly(self):
        self.cfg.write_text("{nope", encoding="utf-8")
        code, _, err = cli("--status", *self.common())
        self.assertEqual(code, 1)
        self.assertIn("collector.json isn't valid JSON", err)

    def test_confirmed_profile_from_config(self):
        self.cfg.write_text(json.dumps({"contract": {"profile": "confirmed", "kinds": ["ocr"], "modes": []}}), encoding="utf-8")
        code, out, err = cli("--sample", *self.common())
        self.assertEqual(code, 0, err)

    def test_sample_still_passes_2_0_1_rules(self):
        contract.validate(sample.make())

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_image_mode_needs_ocr_or_says_why(self):
        try:
            import winrt.windows.media.ocr  # noqa: F401
        except ImportError:
            code, _, err = cli("--once", "--image", str(self.root / "missing.png"), *self.common())
            self.assertEqual(code, 1)
            return
        code, _, err = cli("--once", "--image", str(self.root / "missing.png"), *self.common())
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
