"""Opt-in extras: the ability behind a kill (kill-feed icon), the replay file inspector, and the step before the inbox.
Made-up pictures and made-up files. No Marvel Rivals replay file has been seen, so none is imitated here."""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from timestream_collector import cli, compat, config, contract, inbox, replay_parser as rp, sample  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.enrich import Enricher  # noqa: E402
from timestream_collector.ledger import Ledger, record, same_match  # noqa: E402
from timestream_collector.local_cv import abilityart as aa, calibration, digits, feed as fd  # noqa: E402
from timestream_collector.local_cv.track import MatchTracker  # noqa: E402
from timestream_collector.router import Router  # noqa: E402

ART = aa.AbilityArt.packed(calibration.DATA / "abilityart.npz", calibration.DATA / "abilityseen.npz")
ON = compat.profile({"contract": {"profile": "confirmed"}})
ROWS = [{"heroId": "1036", "name": "Amazing Combo", "count": 3}, {"heroId": "1036", "name": None, "count": 1}]


def quiet(f, *a, **k):
    with contextlib.redirect_stderr(io.StringIO()) as e, contextlib.redirect_stdout(io.StringIO()) as o:
        r = f(*a, **k)
    return r, o.getvalue(), e.getvalue()


def strip(hid: str, name: str, team: str, f: float = 0.48, white: bool = False) -> np.ndarray:
    """A kill feed row with one ability's icon in it, in the team's colour."""
    m = next(m for n, m, _s in ART.shapes[hid] if n == name) / 255
    a = digits.resize(np.repeat(m[..., None], 3, 2).astype(np.float32), round(m.shape[1] * f), round(m.shape[0] * f)).clip(0, 1)
    out = np.full((aa.BAND_H + 40, aa.BAND_W, 3), (225, 225, 225) if white else (70, 30, 40), np.float32)
    y, x = (len(out) - a.shape[0]) // 2, 210
    part = out[y:y + a.shape[0], x:x + a.shape[1]]
    part[:] = part * (1 - a) + np.array((210, 90, 100) if team == "ally" else (50, 60, 230), np.float32) * a
    return out[20:-20].astype(np.uint8)


def kill(t, by, of, by_hero, mine=None, bands=()):
    return fd.Kill(t, t, fd.Row(48, by, of, None, None, mine=mine), by_hero, None, bands=list(bands))


class Icons(unittest.TestCase):
    def test_every_hero_icon_is_told_apart(self):
        """Each packed icon, drawn in a row, gets its own name or none: never another one's."""
        named = wrong = total = 0
        for hid, shapes in ART.shapes.items():
            for name, _m, _s in shapes[:3]:
                got, _s = ART.match([strip(hid, name, "enemy")], "enemy", hid)
                total, named, wrong = total + 1, named + (got == name), wrong + (got not in (None, name))
        self.assertEqual(wrong, 0)
        self.assertGreater(named / total, 0.8)

    def test_looks_the_pages_do_not_show(self):
        """The ones cut out of the feed: the sword of Gorr's ultimate is not his usual one, and his scythe has a name."""
        n = 0
        for hid, shapes in ART.shapes.items():
            for name, m, sizes in shapes:
                if sizes != (1.0,):
                    continue
                b = np.full((aa.BAND_H, aa.BAND_W, 3), 225, np.float32)
                a = m[..., None] / 255
                y = (aa.BAND_H - m.shape[0]) // 2
                part = b[y:y + m.shape[0], 210:210 + m.shape[1]]
                part[:] = part * (1 - a) + np.array((210, 90, 100), np.float32) * a
                self.assertEqual(ART.match([b.astype(np.uint8)], "ally", hid)[0], name)
                n += 1
        self.assertGreaterEqual(n, 10)
        self.assertLess(max(m.shape[1] for s in ART.shapes.values() for _n, m, z in s if z == (1.0,)), 80)      # an icon, no name beside it

    def test_without_the_seen_looks(self):
        self.assertTrue(aa.AbilityArt.packed(calibration.DATA / "abilityart.npz", calibration.DATA / "nothing.npz").shapes)

    def test_your_own_row_on_the_white_bar(self):
        self.assertEqual(ART.match([strip("1036", "Amazing Combo", "ally", white=True)], "ally", "1036")[0], "Amazing Combo")

    def test_nothing_drawn_or_unknown_hero_is_none(self):
        empty = np.full((aa.BAND_H, aa.BAND_W, 3), 225, np.uint8)
        noise = np.random.default_rng(3).integers(0, 255, empty.shape).astype(np.uint8)
        for b in ([], [empty], [noise]):
            self.assertIsNone(ART.match(b, "ally", "1036")[0])
        self.assertIsNone(ART.match([strip("1036", "Amazing Combo", "ally")], "ally", None)[0])
        self.assertIsNone(ART.match([strip("1036", "Amazing Combo", "ally")], "ally", "9999")[0])

    def test_band_off_the_picture(self):
        px = np.zeros((1080, 1920, 4), np.uint8)
        self.assertEqual(aa.band(px, 48, 1.0).shape, (aa.BAND_H, aa.BAND_W, 3))
        self.assertEqual(aa.band(np.zeros((720, 1280, 4), np.uint8), 48, 720 / 1080).shape, (aa.BAND_H, aa.BAND_W, 3))
        self.assertIsNone(aa.band(px, 5, 1.0))

    def test_count_per_ability(self):
        hit = [strip("1036", "Amazing Combo", "ally", white=True)]
        got = MatchTracker(abilities=ART)._abilities([
            (kill(10, "ally", "enemy", "1036", "kill", hit), 0, 7, "kill"),
            (kill(20, "ally", "enemy", "1036", "kill", hit), 0, 8, "kill"),
            (kill(30, "ally", "enemy", "1036", "kill"), 0, 8, "kill"),
            (kill(40, "enemy", "ally", "1036", None, [strip("1036", "Amazing Combo", "enemy")]), 7, 0, "death"),
            (kill(50, "enemy", "ally", "1036", None, hit), 7, 1, None)])          # a teammate's death: not yours
        self.assertEqual(got, {"finalHitsByAbility": [{"heroId": "1036", "name": "Amazing Combo", "count": 2}, {"heroId": "1036", "name": None, "count": 1}],
                               "deathsByAbility": [{"heroId": "1036", "name": "Amazing Combo", "count": 1}]})

    def test_off_means_nothing_kept(self):
        self.assertIsNone(MatchTracker()._abilities([(kill(1, "ally", "enemy", "1036", "kill"), 0, 7, "kill")]))
        self.assertIsNone(LocalCV({})._ability_art())
        self.assertIsNotNone(LocalCV({"enrich": {"enabled": True}})._ability_art())


class Files(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def file(self, name: str, data: bytes) -> Path:
        p = self.d / name
        p.write_bytes(data)
        return p

    @staticmethod
    def unreal(ver=6, encrypted=0, key=b""):
        name = "Secret Name".encode("utf-16-le")
        return (struct.pack("<II", rp.UNREAL_MAGIC, ver) + struct.pack("<iIIi", 600500, 1, 2, -(len(name) // 2)) + name
                + struct.pack("<Iq", 0, 5) + struct.pack("<II", 1, encrypted) + struct.pack("<i", len(key)) + key)

    def test_kinds(self):
        for name, data, kind in (("a.replay", b"\x1f\x8b123456789", "gzip"), ("b.replay", b"\x28\xb5\x2f\xfd12345678", "zstd"), ("c.mp4", b"\0\0\0\x18ftypmp42", "video"),
                                 ("d.replay", b"", "empty"), ("e.replay", b"abc", "unknown"), ("f.json", b"{\"a\": 1}", "json"), ("g.json", b"{\"a\": ", "json")):
            with self.subTest(name=name):
                r = rp.read(self.file(name, data))
                self.assertEqual((r["kind"], r["status"], set(r["data"].values())), (kind, rp.NOT_CAPTURED, {None}))

    def test_unreal_container(self):
        r = rp.read(self.file("a.replay", self.unreal()))
        self.assertEqual((r["kind"], r["encrypted"], r["status"]), ("unreal-replay", False, rp.NOT_CAPTURED))
        self.assertEqual(r["header"], {"version": 6, "durationSec": 600.5, "compressed": True, "encrypted": False})
        self.assertNotIn("Secret", json.dumps(r))
        self.assertEqual(rp.inspect(self.file("b.replay", self.unreal()[:20]))["note"], "damaged or cut short")

    def test_encrypted_is_left_alone(self):
        p = self.file("a.replay", self.unreal(encrypted=1, key=b"KEYKEYKEY"))
        dec = mock.Mock()
        with mock.patch.dict(rp.DECODERS, {"unreal-replay": dec}):
            r = rp.read(p)
        dec.assert_not_called()
        self.assertTrue(r["encrypted"])
        self.assertNotIn("KEYKEY", json.dumps(r))

    def test_no_format_is_claimed(self):
        self.assertEqual(rp.DECODERS, {})

    def test_a_reader_that_fails_or_talks_nonsense_gives_nothing(self):
        p = self.file("a.replay", self.unreal())
        for dec in (mock.Mock(side_effect=KeyError("x")), mock.Mock(return_value={"damageByEnemy": {"somebody": 5}, "damageByAbility": {"X": -1}, "healingReceivedBySource": {"1036": 1.5}})):
            with mock.patch.dict(rp.DECODERS, {"unreal-replay": dec}):
                self.assertEqual(rp.read(p)["status"], rp.NOT_CAPTURED)

    def test_rivalsdata_export_as_counts_only(self):
        j = {"replay": {"code": "123", "duration_seconds": 600.0, "mode": "x"}, "players": {"77777": {"name": "Somebody", "team": 0}},
             "events": [{"type": "kill", "time": 1}, {"type": "ultimate", "time": 2}], "scoreboard": [], "positions": [1, 2]}
        r = rp.read(self.file("replay-1.json", json.dumps(j).encode()))
        self.assertEqual((r["kind"], r["contents"]["kills"], r["contents"]["ultimates"], r["contents"]["positions"]), ("rivalsdata-export", 1, 1, 2))
        self.assertNotIn("Somebody", json.dumps(r))
        self.assertNotIn("77777", json.dumps(r))

    def test_other_files_are_refused(self):
        for n in ("Marvel.log", "pak0.pak", "x.dmp", "GameUserSettings.ini"):
            with self.assertRaises(ValueError):
                rp.inspect(self.file(n, b"hello"))
        with self.assertRaises(ValueError):
            rp.inspect(self.d / "none.replay")

    def test_the_file_of_a_match(self):
        doc = sample.make()
        end = datetime.now().astimezone() - timedelta(hours=1)
        doc["match"].update(endedAt=end.isoformat(), replayId="10540911")
        p = self.file("one.replay", b"x")
        os.utime(p, (end.timestamp() + 30,) * 2)
        self.assertEqual(rp.find(doc, self.d), p)
        q = self.file("two.replay", b"x")
        os.utime(q, (end.timestamp() + 40,) * 2)
        self.assertIsNone(rp.find(doc, self.d))                      # two it could be: neither
        r = self.file("10540911.replay", b"x")
        self.assertEqual(rp.find(doc, self.d), r)
        self.file("110540911.replay", b"x")
        self.assertEqual(rp.find(doc, self.d), r)
        self.assertIsNone(rp.find(doc, self.d / "not there"))

    def test_command_line(self):
        code, out, _e = quiet(cli.main, ["--inspect-replay", str(self.file("a.replay", self.unreal()))])
        self.assertEqual((code, json.loads(out)["status"]), (0, rp.NOT_CAPTURED))
        code, _o, err = quiet(cli.main, ["--inspect-replay", str(self.d / "none.replay")])
        self.assertEqual(code, 1)
        self.assertIn("no such file", err)


class Source:
    name = "local_cv"

    def __init__(self, facts):
        self.facts, self.bad, self.good = {"t": facts}, [], []

    def committed(self, tag):
        self.good.append(tag)

    def failed(self, tag, why):
        self.bad.append(why)


class BeforeTheInbox(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def send(self, facts, enrich, prof=ON, doc=None):
        cfg = {"enrich": {"replay_folder": str(self.d / "demos"), **enrich}}
        r = Router([], self.d / "in", prof, Ledger(self.d), cfg, self.d)
        a = Source(facts)
        ok, _o, err = quiet(r.send, a, "t", doc or sample.make())
        self.assertTrue(ok, a.bad)
        return json.loads(next((self.d / "in").glob("*.json")).read_text(encoding="utf-8")), r, err

    def test_off_by_default(self):
        self.assertIs(config.DEFAULTS["enrich"]["enabled"], False)
        self.assertIs(json.loads((ROOT / "collector.example.json").read_text(encoding="utf-8"))["enrich"]["enabled"], False)
        doc = sample.make()
        self.assertIs(Enricher({}).apply(Source({"finalHitsByAbility": ROWS}), "t", doc), doc)
        got, r, _e = self.send({"finalHitsByAbility": ROWS}, {}, doc=doc)
        self.assertEqual(got, json.loads(contract.dumps(compat.apply(doc, ON))))
        self.assertNotIn("added", r.ledger.records[-1])

    def test_on_adds_it_and_notes_it(self):
        got, r, _e = self.send({"finalHitsByAbility": ROWS}, {"enabled": True})
        self.assertEqual(got["me"]["finalHitsByAbility"], ROWS)
        self.assertEqual(r.ledger.records[-1]["added"], ["finalHitsByAbility"])
        self.assertIsNone(got["me"]["abilities"])

    def test_an_older_inbox_gets_the_match_without_it(self):
        got, _r, _e = self.send({"finalHitsByAbility": ROWS}, {"enabled": True}, compat.LEGACY)
        self.assertNotIn("finalHitsByAbility", got["me"])

    def test_trouble_never_costs_the_match(self):
        for facts in ({"finalHitsByAbility": [{"heroId": "1036", "name": "x", "count": -1}]}, {"finalHitsByAbility": "x"}, 7):
            with self.subTest(facts=facts):
                self.setUp()
                got, _r, err = self.send(facts, {"enabled": True})
                self.assertNotIn("finalHitsByAbility", got["me"])
                self.assertIn("[enrich]", err)

    def test_what_is_there_stays(self):
        doc = sample.make()
        doc["me"]["finalHitsByAbility"] = ROWS[:1]
        out = Enricher({"enrich": {"enabled": True, "replay_files": False}}).apply(Source({"finalHitsByAbility": ROWS}), "t", doc)
        self.assertIs(out, doc)

    def test_same_match_is_still_the_same_match(self):
        doc = sample.make()
        more = Enricher({"enrich": {"enabled": True, "replay_files": False}}).apply(Source({"finalHitsByAbility": ROWS}), "t", doc)
        self.assertTrue(same_match(record(doc), record(more)))

    def test_a_replay_file_through_a_reader(self):
        """The way in for the day a format is known: a stand-in reader, not a real format."""
        doc = sample.make()
        (self.d / "demos").mkdir()
        p = self.d / "demos" / "x.replay"
        p.write_bytes(b"whatever it is")
        os.utime(p, (datetime.fromisoformat(doc["match"]["endedAt"]).timestamp() + 5,) * 2)
        got, _r, err = self.send({}, {"enabled": True}, doc=doc)
        self.assertNotIn("damageByEnemy", got["me"])
        self.assertIn("a replay file of this match is there", err)
        with mock.patch.dict(rp.DECODERS, {"unknown": lambda _p: {"damageByEnemy": {"1036": 900}, "damageByAbility": {"X": 5}}}):
            out, _o, _e = quiet(Enricher({"enrich": {"enabled": True, "replay_folder": str(self.d / "demos")}}).apply, Source({}), "t", doc)
        self.assertEqual((out["me"]["damageByEnemy"], out["me"]["damageByAbility"]), ([{"heroId": "1036", "damage": 900}], [{"name": "X", "damage": 5}]))
        self.assertNotIn("healingReceivedBySource", out["me"])

    def test_contract_rows(self):
        doc = sample.make()
        doc["me"]["deathsByAbility"] = [{"heroId": "1036", "name": "x", "count": 1, "uid": 5}]
        with self.assertRaises(contract.ContractError):
            inbox.write(doc, self.d / "in", "t", ON)


if __name__ == "__main__":
    unittest.main()
