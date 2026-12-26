"""Quick checks, standard library only:  python -m unittest discover -s tests -v"""
from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from timestream_collector import contract, inbox, sample  # noqa: E402
from timestream_collector.adapters.manual_import import ManualImport  # noqa: E402
from timestream_collector.cli import main  # noqa: E402


def run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


class SampleMatchesContract(unittest.TestCase):
    def setUp(self):
        self.doc = sample.make()

    def test_passes_validation(self):
        contract.validate(self.doc)

    def test_top_level(self):
        d = self.doc
        self.assertEqual(d["schema"], "match-ingest.v1")
        self.assertTrue(1 <= len(d["source"]["name"]) <= 40)
        self.assertIn(d["source"]["kind"], contract.KINDS)
        self.assertLessEqual(set(d), {"schema", "source", "match", "me", "lobby", "events", "proficiency", "timeline"})

    def test_match_required_and_nullable(self):
        m = self.doc["match"]
        ended = datetime.fromisoformat(m["endedAt"])
        self.assertIsNotNone(ended.tzinfo, "endedAt needs an offset")
        self.assertLess(ended, datetime.now(timezone.utc))
        self.assertIn(m["mode"], contract.MODES)
        self.assertIn(m["result"], contract.RESULTS)
        for k in ("matchId", "replayId", "durationSec", "map", "score"):
            self.assertIn(k, m)

    def test_me_server_only_fields_are_null(self):
        me = self.doc["me"]
        for k in contract.OWN_SOURCE_ONLY:
            self.assertIn(k, me)
            self.assertIsNone(me[k], k)
        for k in contract.ME_INTS:
            self.assertIn(k, me)
            v = me[k]
            self.assertTrue(v is None or (isinstance(v, int) and not isinstance(v, bool)), k)
        self.assertTrue(all(len(h) == 4 and h.isdigit() for h in me["heroIds"]))
        self.assertIn(me["role"], (*contract.ROLES, None))

    def test_lobby_has_no_uids(self):
        self.assertLessEqual(len(self.doc["lobby"]), 12)
        self.assertEqual(contract._find_uid(self.doc), "")
        for row in self.doc["lobby"]:
            self.assertLessEqual(set(row), set(contract.LOBBY_KEYS))

    def test_events_cover_every_documented_type(self):
        ev = self.doc["events"]
        self.assertEqual({e["type"] for e in ev}, set(contract.EVENT_TYPES))
        for e in ev:
            self.assertGreaterEqual(e["at"], 0)
            self.assertIn("data", e)
        death = next(e for e in ev if e["type"] == "death")
        self.assertIn(death["data"]["cause"], ("picked first", "staggered", "traded", "enemy ult",
                                               "out of position", "caught alone", "no escape"))
        self.assertTrue(next(e for e in ev if e["type"] == "kill")["data"]["byMe"])

    def test_repeat_samples_differ(self):
        notes = {next(e for e in sample.make()["events"] if e["type"] == "note")["data"]["text"] for _ in range(20)}
        self.assertEqual(len(notes), 20)


class RejectsWhatTimestreamRejects(unittest.TestCase):
    def bad(self, mutate):
        d = copy.deepcopy(sample.make())
        mutate(d)
        with self.assertRaises(contract.ContractError):
            contract.validate(d)

    def test_cases(self):
        future = (datetime.now().astimezone() + timedelta(days=2)).isoformat()
        cases = {
            "schema": lambda d: d.update(schema="match-ingest.v9"),
            "no source.name": lambda d: d["source"].pop("name"),
            "long source.name": lambda d: d["source"].update(name="x" * 41),
            "bad kind": lambda d: d["source"].update(kind="overlay"),
            "no endedAt": lambda d: d["match"].pop("endedAt"),
            "future endedAt": lambda d: d["match"].update(endedAt=future),
            "old endedAt": lambda d: d["match"].update(endedAt="2024-11-30T00:00:00+00:00"),
            "no offset": lambda d: d["match"].update(endedAt="2026-12-01T10:00:00"),
            "bad mode": lambda d: d["match"].update(mode="Arcade"),
            "bad result": lambda d: d["match"].update(result="won"),
            "empty heroIds": lambda d: d["me"].update(heroIds=[]),
            "3-digit hero": lambda d: d["me"].update(heroIds=["103"]),
            "negative kills": lambda d: d["me"].update(kills=-1),
            "string number": lambda d: d["me"].update(kills="12"),
            "uid in lobby": lambda d: d["lobby"][1].update(uid="123456789"),
            "playerId in events": lambda d: d["events"][0]["data"].update(playerId="9"),
            "13 lobby rows": lambda d: d.update(lobby=[d["lobby"][0]] * 13),
            "501 events": lambda d: d.update(events=[d["events"][0]] * 501),
            "event without at": lambda d: d["events"][0].pop("at"),
            "long note": lambda d: d["events"][-1]["data"].update(text="x" * 161),
            "replayId not digits": lambda d: d["match"].update(replayId="AB12"),
        }
        for name, fn in cases.items():
            with self.subTest(name):
                self.bad(fn)

    def test_any_uid_in_me_is_refused(self):
        # stricter than Timestream (which allows your own): this tool never sends a player ID at all
        d = sample.make()
        d["me"]["uid"] = "1"
        with self.assertRaises(contract.ContractError):
            contract.validate(d)

    def test_negative_rank_delta_allowed(self):
        d = sample.make()
        d["me"]["rankPointsDelta"] = -18
        contract.validate(d)

    def test_strip_ids_drops_uids(self):
        row = contract.strip_ids({"team": 1, "uid": "42", "playerId": "42", "kills": 1})
        self.assertEqual(row, {"team": 1, "kills": 1})


class InboxWrites(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sample_into_missing_nested_inbox(self):
        box = self.root / "a" / "b" / "inbox"
        code, out, err = run_cli("--sample", "--inbox", str(box))
        self.assertEqual(code, 0, err)
        files = list(box.glob("*.json"))
        self.assertEqual(len(files), 1)
        contract.validate(json.loads(files[0].read_text(encoding="utf-8")))
        self.assertEqual(list(box.glob("*.tmp")), [])

    def test_repeat_runs_never_collide(self):
        for _ in range(10):
            self.assertEqual(run_cli("--sample", "--inbox", str(self.root))[0], 0)
        self.assertEqual(len(list(self.root.glob("*.json"))), 10)

    def test_inbox_that_is_a_file_fails_clearly(self):
        f = self.root / "inbox"
        f.write_text("x")
        code, out, err = run_cli("--sample", "--inbox", str(f))
        self.assertEqual(code, 1)
        self.assertIn("is a file, not a folder", err)

    def test_invalid_doc_writes_nothing(self):
        d = sample.make()
        d["me"]["kills"] = -1
        with self.assertRaises(contract.ContractError):
            inbox.write(d, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_rename_leaves_no_tmp(self):
        with mock.patch("timestream_collector.inbox.os.replace", side_effect=PermissionError(13, "Access is denied")):
            with self.assertRaises(inbox.InboxError):
                inbox.write(sample.make(), self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_write_leaves_no_tmp(self):
        with mock.patch("timestream_collector.inbox.os.fsync", side_effect=OSError(28, "No space left")):
            with self.assertRaises(inbox.InboxError):
                inbox.write(sample.make(), self.root)
        self.assertEqual(list(self.root.iterdir()), [])


class ManualImportAdapter(unittest.TestCase):
    def test_minimal_hand_file(self):
        with tempfile.TemporaryDirectory() as t:
            imp, box = Path(t) / "imports", Path(t) / "inbox"
            imp.mkdir()
            ended = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds")
            (imp / "game1.json").write_text(json.dumps({"endedAt": ended, "mode": "Competitive", "result": "loss",
                                                        "heroId": "1036", "kills": 9, "healingReceived": 5000}))
            (imp / "broken.json").write_text("{nope")
            with mock.patch("timestream_collector.cli.REGISTRY", {"manual_import": lambda **_: ManualImport(imp)}):
                code, out, err = run_cli("--once", "--inbox", str(box), "--state", str(Path(t) / "state"),
                                         "--config", str(Path(t) / "none.json"))      # never the real state or collector.json
            self.assertEqual(code, 0, err)
            sent = list(box.glob("*.json"))
            self.assertEqual(len(sent), 1)
            doc = json.loads(sent[0].read_text(encoding="utf-8"))
            self.assertEqual(doc["me"]["kills"], 9)
            self.assertIsNone(doc["me"]["healingReceived"], "hand files can't carry server-only stats")
            self.assertTrue((imp / "sent" / "game1.json").exists())
            self.assertTrue((imp / "failed" / "broken.json.why.txt").exists())


class Isolation(unittest.TestCase):
    def test_no_reference_to_timestream_code(self):
        for p in (ROOT / "timestream_collector").rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            for needle in ("Ingest17", "RivalsCompanion", "xprogram\\Timestream\\", "xprogram/Timestream/", ".cs\""):
                self.assertNotIn(needle, text, f"{p.name} mentions {needle}")

    def test_cli_runs_as_script(self):
        r = subprocess.run([sys.executable, str(ROOT / "collector.py"), "--version"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
