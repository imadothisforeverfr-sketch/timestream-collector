"""replay_service_adapter: asks a replay service of your choice for YOUR numbers of one match, by replay ID. Opt-in.

Off until collector.json has "replay_service": {"enabled": true, "url": "https://...", "api_key": "..."}. The key can also come
from the TIMESTREAM_REPLAY_SERVICE_KEY environment variable. No service is built in, and none is known that answers this: the
format below is this collector's own, for a service that would be made to fit it.

    POST {url}   Authorization: Bearer {api_key}   {"replayId": "12345678901"}
    -> {"schema": "timestream-replay.v1", "replayId": "12345678901",
        "me": {"healingReceivedBySource": [{"heroId": "1031", "healing": 4200}], "damageByAbility": [{"name": "...", "damage": 900}],
               "damageByEnemy": [{"heroId": "1036", "damage": 3100}]},
        "events": [{"at": 61.5, "type": "kill", "data": {"victimHeroId": "1036"}, "pos": {"x": 0.4, "y": 0.6}}]}

- Sent: the replay ID and the key, nothing else; https only, and a redirect is not followed (the key would go with it).
- Kept: the fields above. Anything else is dropped, names and player IDs of others first of all: heroes only as hero IDs, abilities
  only under names from our own list (null otherwise), events only of the known kinds and without free text.
- timeout_sec is for the whole call. No answer, a wrong one or another schema: the match goes out without it
  ("Not captured locally"). After a failure it waits a while, after 401/403 until the next start. The key is never printed.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, NamedTuple

from .. import contract
from ..config import DEFAULTS
from ..replay_parser import NOT_CAPTURED

ENV_KEY = "TIMESTREAM_REPLAY_SERVICE_KEY"
SCHEMA = "timestream-replay.v1"
FIELDS = {"healingReceivedBySource": "healing", "damageByEnemy": "damage", "damageByAbility": "damage"}
MAX_BODY, MAX_SEC, MAX_WAIT = 1 << 20, 5.0, 900.0
MAX_ROWS, MAX_EVENTS = 60, 400


class Reply(NamedTuple):
    status: int
    body: bytes


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def https_post(url: str, headers: dict, body: bytes, timeout: float) -> Reply:
    req = urllib.request.Request(url, data=body, method="POST", headers={
        **headers, "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "timestream-collector"})
    try:
        with urllib.request.build_opener(_Stay).open(req, timeout=timeout) as r:
            return Reply(r.status, r.read(MAX_BODY + 1))
    except urllib.error.HTTPError as ex:
        ex.close()
        return Reply(ex.code, b"")


def _whole(v, top: int = 10 ** 7) -> int | None:
    return int(v) if contract._int(v) and 0 <= v <= top else None


def ability_names() -> frozenset:
    try:
        import numpy as np
        from ..local_cv.calibration import DATA
        out: set = set()
        for f in ("abilityart.npz", "abilityseen.npz"):   # the same two lists the kill feed's icons are named from
            with np.load(DATA / f, allow_pickle=False) as z:
                out.update(z["names"].tolist())
        return frozenset(out)
    except Exception:                                     # noqa: BLE001  no list, no names: the numbers stay
        return frozenset()


def clean_rows(rows, field: str, names: frozenset = frozenset()) -> list[dict] | None:
    """One row per hero or ability, or None: a hero ID or one of our ability names, and a whole number."""
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        return None
    unit, out = FIELDS[field], {}
    for r in rows:
        n = _whole(r.get(unit)) if isinstance(r, dict) else None
        if n is None:
            return None                                   # half a table would look like a whole one
        if field == "damageByAbility":
            key = r.get("name") if isinstance(r.get("name"), str) and r["name"] in names else None
        elif contract.is_hero_id(r.get("heroId")):
            key = r["heroId"]
        else:
            return None
        out[key] = out.get(key, 0) + n
    return [{"name" if field == "damageByAbility" else "heroId": k, unit: n} for k, n in out.items()] or None


def clean_events(rows, dur: float | None = None) -> list[dict] | None:
    """Your kills, deaths, ults, and the rounds and fights, rebuilt key by key; what doesn't fit is left out."""
    if not isinstance(rows, list) or len(rows) > MAX_EVENTS:
        return None
    end, out = (float(dur) + 5 if contract._num(dur) and dur > 0 else 7200.0), []
    for e in rows:
        d = e.get("data") if isinstance(e, dict) else None
        if not isinstance(e, dict) or not contract._num(e.get("at")) or not 0 <= e["at"] <= end:
            continue
        at, d = round(float(e["at"]), 1), d if isinstance(d, dict) else {}
        n = {k: v for k in ("us", "them") if (v := _whole(d.get(k), 24)) is not None}
        p, pos = e.get("pos"), None
        if isinstance(p, dict) and all(contract._num(p.get(a)) and 0 <= p[a] <= 1 for a in ("x", "y")):
            pos = {"x": round(float(p["x"]), 4), "y": round(float(p["y"]), 4)}
        t = e.get("type")
        if t == "kill" and d.get("byMe", True) is True:
            x = contract.kill_event(at, d.get("victimHeroId"), pos)
        elif t == "death":
            cause = d.get("cause") if isinstance(d.get("cause"), str) else None
            x = contract.death_event(at, d.get("killerHeroId"), cause, pos, **n)
        elif t == "ult" and d.get("state") in ("ready", "used"):
            x = contract.ult_event(at, d["state"], **n)
        elif t == "fight" and d.get("result") in contract.FIGHT_RESULTS and contract._num(d.get("end")) and at <= d["end"] <= end:
            x = contract.fight_event(at, d["end"], d["result"], **n)
        elif t == "round" and (k := _whole(d.get("n"), 9)):
            x = {"at": at, "type": "round", "data": {"n": k, "result": d["result"] if d.get("result") in ("win", "loss") else None}}
        else:
            continue
        if pos and "pos" not in x:
            x["pos"] = pos
        out.append(x)
    return sorted(out, key=lambda x: x["at"]) or None


class ReplayServiceAdapter:
    name = "replay_service"

    def __init__(self, cfg: dict | None = None, http: Callable[[str, dict, bytes, float], Reply] = https_post,
                 clock: Callable[[], float] = time.time):
        self.c = {**DEFAULTS["replay_service"], **((cfg or {}).get("replay_service") or {})}
        self.url = str(self.c.get("url") or "").strip()
        self._key = str(self.c.get("api_key") or os.environ.get(ENV_KEY) or "").strip()
        self.http, self.clock = http, clock
        self.status, self._fails, self._next, self._names = "off", 0, 0.0, None

    @property
    def enabled(self) -> bool:
        return not self.why_off()

    def why_off(self) -> str:
        if self.c.get("enabled") is not True:
            return "replay_service.enabled is false"
        if not self.url:
            return "replay_service.url isn't set"
        try:
            u = urllib.parse.urlsplit(self.url)
            ok = u.scheme == "https" and u.hostname and not u.username and not u.password
        except ValueError:
            ok = False
        if not ok:
            return "replay_service.url must be a plain https address"
        if not self._key:
            return f"no key (replay_service.api_key or {ENV_KEY})"
        if not re.fullmatch(r"[\x21-\x7e]+", self._key):
            return "the key has characters a key can't have"
        return ""

    def _ask(self, code: str) -> Reply | None:
        """The answer, or None when it isn't here in time, however slowly it trickles in."""
        sec = float(self.c["timeout_sec"]) if contract._num(self.c.get("timeout_sec")) else 3.0
        sec, box = min(max(sec, 0.1), MAX_SEC), []

        def go():
            try:
                box.append(self.http(self.url, {"Authorization": f"Bearer {self._key}"}, json.dumps({"replayId": code}).encode(), sec))
            except Exception as ex:                       # noqa: BLE001
                box.append(ex)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(sec)
        got = box[0] if box else None
        if isinstance(got, Exception):
            raise got
        return got

    def _failed(self, tag: str, status: str, why: str) -> dict:
        self._fails += 1
        self.status = status
        self._next = float("inf") if status == "refused" else self.clock() + min(MAX_WAIT, 30.0 * 2 ** (self._fails - 1))
        print(f"[replay_service] {tag}: {why}. {NOT_CAPTURED}", file=sys.stderr)
        return {}

    def fetch(self, tag: str, doc: dict) -> dict:
        """{"me": {...}, "events": [...]} with what could be had for this match; {} when nothing could."""
        code = (doc.get("match") or {}).get("replayId")
        if not self.enabled:
            self.status = "off"
            return {}
        if not (isinstance(code, str) and re.fullmatch(r"\d{6,20}", code)):
            self.status = "no replay ID"
            return {}
        if self.clock() < self._next:
            self.status = "waiting"
            return {}
        try:
            res = self._ask(code)
        except TimeoutError:
            res = None
        except Exception as ex:                           # noqa: BLE001  only its kind: its text could repeat the address or the key
            return self._failed(tag, "error", f"no connection ({type(ex).__name__})")
        if res is None:
            return self._failed(tag, "timeout", "no answer in time")
        if res.status in (401, 403):
            return self._failed(tag, "refused", "the key was refused, no more calls until the next start")
        if res.status == 404:
            self.status = "not there"                     # an answer: the service doesn't have this match
            return {}
        if res.status != 200 or len(res.body) > MAX_BODY:
            return self._failed(tag, "error", f"HTTP {res.status}" if res.status != 200 else "the answer is too long")
        try:
            r = json.loads(res.body.decode("utf-8"))
        except (ValueError, RecursionError):
            return self._failed(tag, "error", "the answer isn't JSON")
        if not isinstance(r, dict) or r.get("schema") != SCHEMA:
            return self._failed(tag, "unknown schema", f"the answer isn't {SCHEMA}")
        if r.get("replayId") != code:
            return self._failed(tag, "error", "the answer is about another replay")
        self._fails = 0
        if self._names is None:
            self._names = ability_names()
        me = r.get("me") if isinstance(r.get("me"), dict) else {}
        out: dict = {"me": {k: v for k in FIELDS if (v := clean_rows(me.get(k), k, self._names))}}
        if ev := clean_events(r.get("events"), (doc.get("match") or {}).get("durationSec")):
            out["events"] = ev
        self.status = "hit" if out["me"] or ev else "empty"
        return out
