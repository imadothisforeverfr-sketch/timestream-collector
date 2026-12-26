"""replay_service_adapter. Every answer here is MADE UP: no real service has ever answered this collector."""
import contextlib
import http.server
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timestream_collector import compat, config, contract, enrich, sample  # noqa: E402
from timestream_collector.adapters import replay_service_adapter as rs  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.router import Router  # noqa: E402

CODE, KEY = "50000000001", "made-up-key-123"
ON = {"enabled": True, "url": "https://replays.invalid/v1", "api_key": KEY}
PROF = compat.profile({"contract": {"profile": "confirmed"}})
ABILITY = sorted(rs.ability_names())[0]
ME = {"healingReceivedBySource": [{"heroId": "1031", "healing": 4200}], "damageByAbility": [{"name": ABILITY, "damage": 900}],
      "damageByEnemy": [{"heroId": "1036", "damage": 3100}]}
EVENTS = [{"at": 70, "type": "death", "data": {"killerHeroId": "1036"}}, {"at": 61.5, "type": "kill", "data": {"victimHeroId": "1036"}, "pos": {"x": 0.4, "y": 0.6}},
          {"at": 60, "type": "ult", "data": {"state": "used"}}, {"at": 58, "type": "fight", "data": {"end": 75, "result": "win", "us": 3, "them": 1}}]


def answer(**k):
    return {"schema": rs.SCHEMA, "replayId": CODE, "me": ME, "events": EVENTS, **k}


class Http:
    def __init__(self, reply, status=200):
        self.reply, self.status, self.calls = reply, status, []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, headers, json.loads(body), timeout))
        if isinstance(self.reply, Exception):
            raise self.reply
        if callable(self.reply):
            self.reply()
        return rs.Reply(self.status, self.reply if isinstance(self.reply, bytes) else json.dumps(None if callable(self.reply) else self.reply).encode())


class Source:
    name = "local_cv"

    def committed(self, tag):
        pass

    def failed(self, tag, why):
        self.bad = why


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.doc = sample.make()
        self.doc["match"]["replayId"] = CODE
        self.doc.pop("events", None)

    def send(self, http, service=ON, doc=None, prof=PROF):
        """Through the router into an inbox: (the file, the adapter's calls, what was printed, the router)."""
        box = self.d / f"in{len(list(self.d.iterdir()))}"
        out, make = io.StringIO(), rs.ReplayServiceAdapter
        with mock.patch.object(enrich, "ReplayServiceAdapter", lambda c: make(c, http)), \
                contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            r = Router([], box, prof, Ledger(box), {"replay_service": service} if service is not None else {}, box)
            self.assertTrue(r.send(Source(), "t", doc or self.doc))
        f, = box.glob("*.json") if not (box / "sent.json").exists() else [p for p in box.glob("*.json") if p.name != "sent.json"]
        self.assertEqual(list(box.glob("*.tmp")), [])
        self.assertNotIn(KEY, out.getvalue() + f.read_text(encoding="utf-8") + (box / "sent.json").read_text(encoding="utf-8"))
        return json.loads(f.read_text(encoding="utf-8")), http.calls, out.getvalue(), r

    def plain(self, doc=None):
        return json.loads(contract.dumps(compat.apply(doc or self.doc, PROF)))


class Answers(Base):
    def test_a_valid_answer(self):
        got, calls, _o, r = self.send(Http(answer()))
        for k, v in ME.items():
            self.assertEqual(got["me"][k], v)
        self.assertEqual([(e["at"], e["type"]) for e in got["events"]], [(58.0, "fight"), (60.0, "ult"), (61.5, "kill"), (70.0, "death")])
        self.assertEqual(got["events"][2]["pos"], {"x": 0.4, "y": 0.6})
        self.assertEqual(r.ledger.records[-1]["service"], [*rs.FIELDS, "events"])
        self.assertEqual({k: v for k, v in got["me"].items() if k not in ME}, self.plain()["me"])

    def test_only_the_id_and_the_key_leave(self):
        _g, calls, _o, _r = self.send(Http(answer()))
        self.assertEqual(calls, [(ON["url"], {"Authorization": f"Bearer {KEY}"}, {"replayId": CODE}, 3.0)])

    def test_what_is_there_stays(self):
        mine = [{"at": 5.0, "type": "ult", "data": {"state": "ready"}}]
        doc = {**self.doc, "events": mine, "me": {**self.doc["me"], "damageByEnemy": [{"heroId": "1040", "damage": 1}]}}
        got, *_ = self.send(Http(answer()), doc=doc)
        self.assertEqual((got["events"], got["me"]["damageByEnemy"]), (mine, [{"heroId": "1040", "damage": 1}]))

    def test_an_older_inbox(self):
        got, *_ = self.send(Http(answer()), prof=compat.LEGACY)
        self.assertFalse(set(ME) & set(got["me"]))

    def test_the_first_one_counts(self):
        h = Http(answer())
        *_, r = self.send(h)
        s = Source()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(r.send(s, "again", self.doc))
        self.assertEqual(len(h.calls), 1)

    def test_nobody_else_gets_through(self):
        other, name = "999000111", "SomeEnemyName"
        bad = answer(players=[{"uid": other, "name": name}], me={
            "uid": other, "healingReceivedBySource": [{"heroId": "1031", "healing": 4200, "uid": other, "name": name}],
            "damageByAbility": [{"name": name, "damage": 5}, {"name": ABILITY, "damage": 6, "player_uid": other}],
            "damageByEnemy": [{"heroId": other, "damage": 7}], "topEnemy": name},
            events=[{"at": 1, "type": "kill", "playerId": other, "data": {"victimHeroId": other, "victimName": name}},
                    {"at": 2, "type": "death", "data": {"killerHeroId": "1036", "killerUid": other, "cause": name}},
                    {"at": 3, "type": "note", "data": {"text": name}}, {"at": 4, "type": name}, {"at": 5, "type": "objective", "data": {"text": other}},
                    {"at": 6, "type": "kill", "data": {"byMe": False, "victimHeroId": "1036"}}])
        got, _c, out, _r = self.send(Http(bad))
        text = json.dumps(got) + out
        self.assertNotIn(other, text)
        self.assertNotIn(name, text)
        self.assertEqual(got["me"]["healingReceivedBySource"], [{"heroId": "1031", "healing": 4200}])
        self.assertEqual(got["me"]["damageByAbility"], [{"name": None, "damage": 5}, {"name": ABILITY, "damage": 6}])
        self.assertNotIn("damageByEnemy", got["me"])
        self.assertEqual([e["type"] for e in got["events"]], ["kill", "death"])


class Fallbacks(Base):
    def test_off_by_default_and_nothing_built_in(self):
        for c in (config.DEFAULTS, json.loads((ROOT / "collector.example.json").read_text(encoding="utf-8"))):
            self.assertEqual((c["replay_service"]["enabled"], c["replay_service"]["url"], c["replay_service"]["api_key"]), (False, "", ""))

    def test_off_no_address_or_no_key_asks_nothing(self):
        with mock.patch.dict("os.environ"):
            rs.os.environ.pop(rs.ENV_KEY, None)
            for s in (None, {}, {**ON, "enabled": False}, {**ON, "url": ""}, {**ON, "api_key": ""}, {**ON, "url": "http://replays.invalid"},
                      {**ON, "url": "https://me:pw@replays.invalid"}, {**ON, "api_key": "a\nb"}, {**ON, "enabled": "yes"}):
                with self.subTest(service=s):
                    h = Http(answer())
                    got, calls, out, r = self.send(h, s)
                    self.assertEqual((got, calls, r.enricher.service), (self.plain(), [], None))
                    self.assertNotIn("replay_service", out)

    def test_no_replay_id_asks_nothing(self):
        self.doc["match"]["replayId"] = None
        got, calls, *_ = self.send(Http(answer()))
        self.assertEqual((got, calls), (self.plain(), []))

    def test_trouble_never_costs_the_match(self):
        for h in (Http(TimeoutError()), Http(OSError(KEY)), Http(ValueError(f"Invalid header {KEY}")), Http(b"<html>"), Http(b"[" * 100000), Http({}, 500), Http({}, 401),
                  Http({}, 302), Http({}, 404), Http([]), Http(b"x" * (rs.MAX_BODY + 1)), Http(answer(schema="timestream-replay.v2")),
                  Http(answer(schema=None)), Http(answer(replayId="50000000002")), Http(answer(me=7, events="x")),
                  Http(answer(me={"damageByEnemy": [{"heroId": "1036", "damage": -5}], "damageByAbility": [{"name": ABILITY}]}, events=[7, {"at": "x"}]))):
            with self.subTest(reply=repr(h.reply)[:60], status=h.status):
                got, calls, out, r = self.send(h)
                self.assertEqual((got, len(calls)), (self.plain(), 1))
                self.assertNotIn("service", r.ledger.records[-1])

    def test_a_slow_one_is_not_waited_for(self):
        t = time.perf_counter()
        got, _c, out, _r = self.send(Http(lambda: time.sleep(2)), {**ON, "timeout_sec": 0.2})
        self.assertLess(time.perf_counter() - t, 1.5)
        self.assertEqual(got, self.plain())
        self.assertIn("Not captured locally", out)

    def test_it_waits_after_a_failure(self):
        now, h = [1000.0], Http({}, 500)
        a = rs.ReplayServiceAdapter({"replay_service": ON}, h, lambda: now[0])
        with contextlib.redirect_stderr(io.StringIO()):
            for add, calls in ((0, 1), (10, 1), (25, 2), (40, 2), (30, 3)):
                now[0] += add
                a.fetch("t", self.doc)
                self.assertEqual(len(h.calls), calls)
            h.status, now[0] = 401, 1e6
            a.fetch("t", self.doc)
            now[0] = 1e9
            a.fetch("t", self.doc)
        self.assertEqual((len(h.calls), a.status), (4, "waiting"))

    def test_a_redirect_is_not_followed(self):
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(302)
                self.send_header("Location", "/other")
                self.end_headers()
            do_GET = do_POST

            def log_message(self, *a):
                pass
        s = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        r = rs.https_post(f"http://127.0.0.1:{s.server_port}/a", {"Authorization": "Bearer x"}, b"{}", 3)
        self.assertEqual((r.status, seen), (302, ["/a"]))


if __name__ == "__main__":
    unittest.main()
