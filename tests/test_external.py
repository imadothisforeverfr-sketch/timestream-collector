"""external_adapter (MarvelRivalsAPI v2, opt-in), the cascade router and cross-source dedupe.
No network: every HTTP reply is a fake built from tests/fixtures (synthetic IDs). Standard library only."""
from __future__ import annotations

import io
import json
import socket
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

from make_fixtures import FIXTURE_UID, OTHER_UID, api_history, api_match  # noqa: E402
from test_local_cv import ME, PATHLIKE, FakeOcr, all_keys, cli, frame  # noqa: E402
from timestream_collector import compat, config, contract  # noqa: E402
from timestream_collector.adapters import external_adapter as X  # noqa: E402
from timestream_collector.adapters.external_adapter import ExternalAdapter, HttpResult  # noqa: E402
from timestream_collector.adapters.local_cv import LocalCV  # noqa: E402
from timestream_collector.adapters.manual_import import ManualImport  # noqa: E402
from timestream_collector.ledger import Ledger  # noqa: E402
from timestream_collector.router import Router  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
KEY = "test-key-not-real"


class FakeHttp:
    """Replies in order (the last one repeats). A reply is a dict body, an int status, or an exception."""
    def __init__(self, *replies, headers=None):
        self.replies, self.headers, self.calls = list(replies), headers or {}, []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, BaseException):
            raise r
        if isinstance(r, int):
            return HttpResult(r, self.headers, b'{"error":true,"message":"fixture"}')
        return HttpResult(200, {}, json.dumps(r).encode())


def recent(**kw):
    """An API match that ended a minute ago (so it lines up with a screen read made now)."""
    return api_match(end=int(time.time()) - 60, **kw)


def silent(fn, *a, **kw):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return fn(*a, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.box, self.state = self.root / "inbox", self.root / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def cfg(self, **ext):
        return {"own_uid": FIXTURE_UID,
                "external": {"enabled": True, "api_key": KEY, "cache_ttl_sec": 0, "min_interval_sec": 0,
                             "backfill_hours": 72, "game_modes": {"1": "Quick Play", "2": "Competitive"}, **ext},
                "local_cv": {"my_name": ME, "clear_frames": 2, "cooldown_sec": 3}}

    def ext(self, http, state=None, **ext):
        return ExternalAdapter(self.cfg(**ext), state_dir=state or self.state, http=http)

    def cv(self, names, order):
        return LocalCV(self.cfg(), state_dir=self.state, frames=iter([frame(i) for i in order]), ocr=FakeOcr(names))

    def router(self, *adapters, prof=compat.LEGACY):
        return Router(list(adapters), self.box, prof, Ledger(self.state), self.cfg(), self.state)

    def sent(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.box.glob("*.json"))]


# --------------------------------------------------------------------------- off by default
class OptIn(Base):
    def test_off_by_default(self):
        self.assertFalse(config.DEFAULTS["external"]["enabled"])
        example = json.loads((ROOT / "collector.example.json").read_text(encoding="utf-8"))
        self.assertFalse(example["external"]["enabled"])
        self.assertEqual(example["external"]["api_key"], "")
        http = FakeHttp(api_history(recent()))
        for cfg in ({}, {"external": {"enabled": True, "api_key": KEY}},          # no own_uid
                    {"own_uid": FIXTURE_UID, "external": {"enabled": True}},     # no key
                    {"own_uid": FIXTURE_UID, "external": {"api_key": KEY}}):     # not enabled
            with self.subTest(cfg=cfg), mock.patch.dict("os.environ", {X.ENV_KEY: ""}):
                a = ExternalAdapter(cfg, state_dir=self.state, http=http)
                self.assertFalse(a.enabled)
                self.assertEqual(list(a.poll()), [])
        self.assertEqual(http.calls, [])

    def test_sample_and_status_never_touch_the_network(self):
        boom = mock.Mock(side_effect=AssertionError("network call"))
        args = ("--inbox", str(self.box), "--state", str(self.state))
        with mock.patch.object(X, "urllib_get", boom), mock.patch("urllib.request.urlopen", boom):
            self.assertEqual(cli("--sample", *args)[0], 0)
            code, out, _ = cli("--status", *args)
            self.assertEqual(code, 0)
            self.assertEqual(len(json.loads(out)["waiting"]), 1)
            self.assertEqual(cli("--once", *args)[0], 0)         # API off: nothing happens
        boom.assert_not_called()


# --------------------------------------------------------------------------- API replies
class Api(Base):
    def test_hit_writes_your_match_only(self):
        http = FakeHttp(json.loads((FIX / "api_match_history.json").read_text(encoding="utf-8")))
        a = self.ext(http, season=4, limit=10, game_mode=1, backfill_hours=24 * 3650)   # the fixture's dates are fixed
        self.assertEqual(silent(self.router(a).run), 2)
        url, headers = http.calls[0]
        self.assertTrue(url.startswith(f"https://marvelrivalsapi.com/api/v2/player/{FIXTURE_UID}/match-history?"))
        self.assertIn("season=4", url)
        self.assertIn("limit=10", url)
        self.assertIn("game_mode=1", url)
        self.assertEqual(headers, {"x-api-key": KEY})
        second, first = sorted(self.sent(), key=lambda d: d["match"]["matchId"])   # 0001, 0002
        for doc in (first, second):
            contract.validate(doc)
            text = json.dumps(doc)
            self.assertNotIn(FIXTURE_UID, text)
            self.assertNotIn(OTHER_UID, text)
            self.assertNotIn(KEY, text)
            self.assertIsNone(PATHLIKE.search(text))
            self.assertFalse({"uid", "playerId", "player_id", "player_uid", "mvp_uid"} & set(all_keys(doc)))
            for k in contract.OWN_SOURCE_ONLY + ("damageBlocked", "finalHits"):   # not in v2: unknown, never 0
                self.assertIsNone(doc["me"][k], k)
            self.assertEqual((doc["source"]["kind"], doc["source"]["method"], doc["source"]["needs_review"]),
                             ("other", "api", False))
        m = first["match"]
        self.assertEqual((m["matchId"], m["mode"], m["result"], m["durationSec"]), ("fx-match-0002", "Competitive", "loss", 761))
        self.assertEqual(second["me"]["heroIds"], ["1024"])
        self.assertEqual((second["me"]["kills"], second["me"]["damageDealt"], second["me"]["healingGiven"],
                          second["me"]["damageTaken"]), (18, 24512, 3210, 9100))
        self.assertEqual(second["match"]["endedAt"][:19],
                         __import__("datetime").datetime.fromtimestamp(1797500000).isoformat()[:19])
        # cache file holds your rows only: no key, no player IDs
        cache = (self.state / "api-cache.json").read_text(encoding="utf-8")
        for s in (KEY, FIXTURE_UID, OTHER_UID):
            self.assertNotIn(s, cache)

    def test_unknown_game_mode_goes_in_as_other(self):
        http = FakeHttp(api_history(recent(mode_id=99)))
        silent(self.router(self.ext(http)).run)
        (doc,) = self.sent()
        self.assertEqual((doc["match"]["mode"], doc["match"]["modeName"]), ("Other", "game_mode 99"))

    def test_cache_and_min_interval_limit_calls(self):
        http = FakeHttp(api_history(recent()))
        a = self.ext(http, cache_ttl_sec=300, min_interval_sec=120)
        r = self.router(a)
        silent(r.run)
        silent(r.run)
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(a.status, "cache")
        self.assertEqual(len(self.sent()), 1)

    def test_429_waits_for_rate_limit_reset(self):
        reset = time.time() + 300
        http = FakeHttp(429, headers={"X-RateLimit-Reset": str(int(reset))})
        a = self.ext(http)
        silent(a.poll)
        self.assertEqual(a.status, "backoff")
        silent(a.poll)
        self.assertEqual(len(http.calls), 1)      # no second call before the reset time
        self.assertAlmostEqual(a._st["next_allowed"], int(reset), delta=1)
        b = self.ext(FakeHttp(429, headers={"Retry-After": "30"}), state=self.root / "s2")   # seconds from now
        silent(b.poll)
        self.assertAlmostEqual(b._st["next_allowed"], time.time() + 30, delta=2)

    def test_timeout_backs_off_and_401_stops(self):
        http = FakeHttp(socket.timeout("timed out"))
        a = self.ext(http)
        silent(a.poll)
        self.assertEqual(a.status, "timeout")
        self.assertGreaterEqual(a._st["next_allowed"] - time.time(), 29)
        bad = FakeHttp(401)
        b = self.ext(bad, state=self.root / "s2")
        silent(b.poll)
        silent(b.poll)
        self.assertEqual((b.status, len(bad.calls)), ("unauthorized", 1))
        nf = self.ext(FakeHttp(404), state=self.root / "s3")
        silent(nf.poll)
        self.assertEqual(nf.status, "not_found")

    def test_uid_mismatch_goes_to_state_rejected(self):
        http = FakeHttp(json.loads((FIX / "api_match_history_other_account.json").read_text(encoding="utf-8")))
        self.assertEqual(silent(self.router(self.ext(http, backfill_hours=24 * 3650)).run), 0)
        self.assertFalse(self.box.exists() and list(self.box.glob("*.json")))
        rej = self.state / "rejected"
        self.assertEqual(sorted(p.name for p in rej.iterdir()),
                         ["api-fx-match-0003.json", "api-fx-match-0003.json.why.txt"])
        self.assertIn("isn't own_uid", (rej / "api-fx-match-0003.json.why.txt").read_text(encoding="utf-8"))
        text = (rej / "api-fx-match-0003.json").read_text(encoding="utf-8")
        self.assertNotIn(OTHER_UID, text)
        self.assertNotIn(FIXTURE_UID, text)


# --------------------------------------------------------------------------- cascade + dedupe
class Cascade(Base):
    QP = ["scoreboard_qp_1080p"]

    def test_api_copy_replaces_a_held_screen_read(self):
        http = FakeHttp(api_history(), api_history(), api_history(recent()))   # miss, miss, then the match
        r = self.router(self.ext(http), self.cv(self.QP, [0, 0, 0]))
        self.assertEqual(silent(r.run), 0)
        self.assertEqual(silent(r.run), 0)                 # screen read agreed, held for the API
        self.assertEqual(len(r.pending), 1)
        self.assertEqual(silent(r.run), 1)                 # API copy sent, screen read dropped
        self.assertEqual(r.pending, [])
        self.assertEqual(silent(r.flush), 0)
        (doc,) = self.sent()
        self.assertEqual(doc["source"]["method"], "api")

    def test_429_falls_back_to_the_screen_read(self):
        http = FakeHttp(429, headers={"X-RateLimit-Reset": str(int(time.time()) + 600)})
        r = self.router(self.ext(http), self.cv(self.QP, [0, 0]))
        self.assertEqual(silent(r.run) + silent(r.run), 1)
        (doc,) = self.sent()
        self.assertEqual(doc["source"]["method"], "ocr")

    def test_timeout_falls_back_and_late_api_copy_is_not_sent_twice(self):
        http = FakeHttp(socket.timeout("timed out"))
        ext = self.ext(http)
        r = self.router(ext, self.cv(self.QP, [0, 0, 0]))
        self.assertEqual(silent(r.run) + silent(r.run), 1)
        self.assertEqual(self.sent()[0]["source"]["method"], "ocr")
        ext.http, ext._st["next_allowed"] = FakeHttp(api_history(recent())), 0   # the API is back
        self.assertEqual(silent(r.run), 0)                  # same match: Timestream keeps the first copy
        self.assertEqual(len(self.sent()), 1)

    def test_grace_time_runs_out_on_api_miss(self):
        now = [1000.0]
        http = FakeHttp(api_history())
        r = Router([self.ext(http), self.cv(self.QP, [0, 0, 0, 0])], self.box, compat.LEGACY,
                   Ledger(self.state), {"router": {"ocr_grace_sec": 60}}, self.state, clock=lambda: now[0])
        silent(r.run)
        silent(r.run)
        self.assertEqual(len(r.pending), 1)
        now[0] += 61
        self.assertEqual(silent(r.run), 1)
        self.assertEqual(self.sent()[0]["source"]["method"], "ocr")

    def test_18v18_screen_reads_are_not_held(self):
        r = self.router(self.ext(FakeHttp(api_history())), self.cv(["scoreboard_18v18"], [0, 0]))
        self.assertEqual(silent(r.run) + silent(r.run), 1)
        self.assertEqual(self.sent()[0]["match"]["modeName"], "18v18")

    def test_api_off_sends_screen_reads_at_once(self):
        cv = self.cv(self.QP, [0, 0])
        r = Router([ExternalAdapter({}, state_dir=self.state, http=FakeHttp(500)), cv], self.box, compat.LEGACY,
                   Ledger(self.state), self.cfg(), self.state)
        self.assertEqual(silent(r.run) + silent(r.run), 1)

    def test_api_resolves_a_draft(self):
        http = FakeHttp(api_history(), api_history(),
                        api_history(recent(hero=1036, kda=(7, 7, 7), damage=11000.0, heal=0.0)))
        r = self.router(self.ext(http), self.cv(["scoreboard_no_hero_text"], [0, 0, 0]))
        silent(r.run)
        silent(r.run)
        (draft,) = (self.state / "drafts").glob("*.json")
        self.assertEqual(silent(r.run), 1)
        self.assertFalse(draft.exists())
        self.assertTrue((self.state / "drafts" / "resolved" / draft.name).exists())
        self.assertEqual(self.sent()[0]["source"]["method"], "api")

    def test_hand_entry_and_api_copy_of_one_match_id(self):
        imp = self.root / "imports"
        imp.mkdir()
        hand = {"endedAt": "2026-12-17T20:00:00-05:00", "mode": "Quick Play", "result": "win", "heroId": "1024",
                "kills": 18, "deaths": 4, "assists": 9, "matchId": "fx-match-0001"}
        (imp / "hand.json").write_text(json.dumps(hand), encoding="utf-8")
        http = FakeHttp(api_history(api_match(end=int(time.time()) - 3600)))   # matchId fx-match-0001
        r = self.router(self.ext(http), ManualImport(imp))
        self.assertEqual(silent(r.run), 1)                  # API first, the hand copy is a duplicate
        (doc,) = self.sent()
        self.assertEqual(doc["source"]["method"], "api")
        why = (imp / "failed" / "hand.json.why.txt").read_text(encoding="utf-8")
        self.assertIn("already sent (match)", why)

    def test_ledger_reads_the_v0_2_0_file(self):
        self.state.mkdir(parents=True)
        (self.state / "sent.json").write_text(json.dumps({"match:abc": 1.0}), encoding="utf-8")
        led = Ledger(self.state)
        self.assertEqual(led.seen({"match": {"matchId": "abc"}, "source": {}}), "match:abc")



# --------------------------------------------------------------------------- confirmed contract (2026-12-18)
class ConfirmedContract(Base):
    CONFIRMED = compat.profile({"contract": {"profile": "confirmed"}})

    def api_docs(self, prof):
        silent(Router([self.ext(FakeHttp(api_history(recent())))], self.box, prof, Ledger(self.state),
                      self.cfg(), self.state).run)
        return self.sent()

    def test_confirmed_enums_are_built_in(self):
        self.assertEqual(contract.CONFIRMED_KINDS,
                         ("screen-capture", "ocr", "manual", "replay-review", "external_adapter", "other"))
        self.assertEqual(contract.CONFIRMED_MODES, ("Quick Play", "Competitive", "18v18", "Other"))
        self.assertEqual(contract.RESULTS, ("win", "loss", "draw"))
        p = self.CONFIRMED
        self.assertEqual((p.grind_mode, p.ocr_kind, p.api_kind), ("18v18", "ocr", "external_adapter"))
        example = json.loads((ROOT / "collector.example.json").read_text(encoding="utf-8"))
        self.assertEqual(compat.profile(example), p)
        self.assertIs(compat.profile(config.load(self.root / "missing.json")), compat.LEGACY)   # no collector.json

    def test_api_files_use_external_adapter_kind(self):
        (doc,) = self.api_docs(self.CONFIRMED)
        self.assertEqual(doc["source"]["kind"], "external_adapter")
        contract.validate(doc, modes=self.CONFIRMED.modes, kinds=self.CONFIRMED.kinds)
        for k in ("damageBlocked", "finalHits"):
            self.assertIsNone(doc["me"][k])               # "Not captured locally" in Timestream, never 0
        self.assertIsNone(doc["match"]["replayId"])

    def test_api_files_on_a_2_0_1_inbox_stay_other(self):
        (doc,) = self.api_docs(compat.LEGACY)
        self.assertEqual((doc["source"]["kind"], doc["source"]["method"]), ("other", "api"))
        contract.validate(doc)

    def test_api_18v18_goes_in_natively(self):
        ext = self.ext(FakeHttp(api_history(recent(mode_id=7))), game_modes={"7": "18v18"})
        silent(Router([ext], self.box, self.CONFIRMED, Ledger(self.state), self.cfg(), self.state).run)
        (doc,) = self.sent()
        self.assertEqual((doc["match"]["mode"], doc["match"]["modeName"]), ("18v18", "18v18"))

    def test_draw_is_a_result(self):
        doc = json.loads(json.dumps(self.api_docs(self.CONFIRMED)[0]))
        doc["match"]["result"] = "draw"
        contract.validate(doc, modes=self.CONFIRMED.modes, kinds=self.CONFIRMED.kinds)

    def test_confidence_is_a_number_and_needs_review_a_bool(self):
        (doc,) = self.api_docs(self.CONFIRMED)
        self.assertEqual((doc["source"]["confidence"], doc["source"]["needs_review"]), (0.95, False))
        for bad in ({"confidence": 1.5}, {"confidence": {"overall": 0.9}}, {"needs_review": "yes"}):
            with self.subTest(bad=bad), self.assertRaises(contract.ContractError):
                contract.validate({**doc, "source": {**doc["source"], **bad}},
                                  modes=self.CONFIRMED.modes, kinds=self.CONFIRMED.kinds)

    def test_any_key_ending_in_uid_is_refused(self):
        (doc,) = self.api_docs(self.CONFIRMED)
        kw = {"modes": self.CONFIRMED.modes, "kinds": self.CONFIRMED.kinds}
        for where, key in (("match", "mvp_uid"), ("match", "svp_uid"), ("match", "player_uid"),
                           ("source", "playerId"), ("me", "player_uid"), ("me", "uid")):
            with self.subTest(key=f"{where}.{key}"), self.assertRaises(contract.ContractError):
                bad = json.loads(json.dumps(doc))
                bad[where][key] = FIXTURE_UID
                contract.validate(bad, **kw)
        for key in ("player_uid", "mvp_uid", "playerId"):
            self.assertTrue(contract.is_uid_key(key))
        self.assertFalse(contract.is_uid_key("uidCount"))   # starts with uid, doesn't end with it

    def test_player_uid_in_hand_files_follows_own_uid(self):
        imp = self.root / "imports"
        imp.mkdir()
        hand = {"endedAt": "2026-12-17T20:00:00-05:00", "mode": "Quick Play", "result": "draw", "heroId": "1024"}
        (imp / "mine.json").write_text(json.dumps({**hand, "player_uid": FIXTURE_UID}), encoding="utf-8")
        (imp / "theirs.json").write_text(json.dumps({**hand, "player_uid": OTHER_UID, "kills": 3}), encoding="utf-8")
        r = Router([ManualImport(imp, own_uid=FIXTURE_UID)], self.box, self.CONFIRMED, Ledger(self.state))
        self.assertEqual(silent(r.run), 1)
        (doc,) = self.sent()
        self.assertEqual(doc["match"]["result"], "draw")
        self.assertNotIn(FIXTURE_UID, json.dumps(doc))
        self.assertIn("isn't your player ID", (imp / "failed" / "theirs.json.why.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
