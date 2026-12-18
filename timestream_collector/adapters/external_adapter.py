"""external_adapter: YOUR post-match history from MarvelRivalsAPI.com (v2), opt-in.

Off until collector.json has "external": {"enabled": true, "api_key": "..."} AND "own_uid". The key can also
come from the TIMESTREAM_COLLECTOR_API_KEY environment variable.

- One call: GET {base_url}/api/v2/player/{own_uid}/match-history with the x-api-key header and the query
  parameters season, page, limit, skip, game_mode, timestamp (only those you set). UID first: it never looks
  players up by name, and never asks about anyone else.
- Only your own row is used: a match whose match_player.player_uid isn't own_uid goes to state\\rejected\\.
  mvp_uid / svp_uid and every other player field are dropped; nothing about other players is cached.
- Not in v2 (stay null): replay ID, damage blocked, final hits, healing received, damage boost, abilities.
- Rate limits: 429 waits until X-RateLimit-Reset (epoch seconds; small values are read as seconds from now)
  or Retry-After; timeouts and 5xx back off 30 s, 60 s, ... up to 15 min; 401/403 stop calls until restart.
- Cache: the mapped matches (your rows only) are kept in state\\api-cache.json for cache_ttl_sec, and calls are
  at least min_interval_sec apart.
Never: scraping, live match / ban-pick / enemy roster lookups, game memory or files.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from .. import __version__, contract
from ..config import DEFAULTS, ROOT

ENV_KEY = "TIMESTREAM_COLLECTOR_API_KEY"
QUERY_KEYS = ("season", "page", "limit", "skip", "game_mode", "timestamp")
FAILING = ("timeout", "error", "unauthorized", "backoff", "not_found")


class HttpResult:
    def __init__(self, status: int, headers: dict, body: bytes):
        self.status, self.headers, self.body = status, {k.lower(): v for k, v in headers.items()}, body


def urllib_get(url: str, headers: dict, timeout: float) -> HttpResult:
    req = urllib.request.Request(url, headers={**headers, "Accept": "application/json",
                                               "User-Agent": f"timestream-collector/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return HttpResult(r.status, dict(r.headers), r.read())
    except urllib.error.HTTPError as ex:
        return HttpResult(ex.code, dict(ex.headers or {}), ex.read() if ex.fp else b"")


class ExternalAdapter:
    name = "external_adapter"
    source_kind = "other"

    def __init__(self, cfg: dict | None = None, state_dir: Path | None = None,
                 http: Callable[[str, dict, float], HttpResult] = urllib_get, clock: Callable[[], float] = time.time):
        cfg = cfg or {}
        self.c = {**DEFAULTS["external"], **(cfg.get("external") or {})}
        self.own_uid = str(cfg.get("own_uid") or "").strip()
        self.key = str(self.c.get("api_key") or os.environ.get(ENV_KEY) or "").strip()
        self.state_dir = Path(state_dir) if state_dir else ROOT / "state"
        self.http, self.clock = http, clock
        self.status = "disabled"
        self._docs: dict[str, dict] = {}
        self._st = self._load("api-state.json") or {}
        self._cache = self._load("api-cache.json") or {}

    # ---- on / off
    @property
    def enabled(self) -> bool:
        return bool(self.c.get("enabled")) and bool(self.key) and bool(self.own_uid)

    def why_off(self) -> str:
        if not self.c.get("enabled"):
            return "external.enabled is false"
        if not self.key:
            return "no API key (external.api_key or %s)" % ENV_KEY
        if not self.own_uid:
            return "own_uid isn't set"
        return ""

    # ---- small state files (no key, no other players)
    def _load(self, name: str):
        try:
            return json.loads((self.state_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save(self, name: str, data) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        p = self.state_dir / name
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, p)

    def url(self) -> str:
        q = {k: self.c[k] for k in QUERY_KEYS if self.c.get(k) not in (None, "")}
        base = str(self.c["base_url"]).rstrip("/")
        u = f"{base}/api/v2/player/{urllib.parse.quote(self.own_uid, safe='')}/match-history"
        return u + ("?" + urllib.parse.urlencode(q) if q else "")

    # ---- fetching
    def fetch(self) -> list[dict] | None:
        """Mapped matches (your rows only), from the cache or one API call. None when nothing could be had."""
        now = self.clock()
        u = self.url()
        ck = hashlib.sha1(u.encode()).hexdigest()[:16]
        hit = self._cache.get(ck)
        if hit and now - hit["at"] < float(self.c["cache_ttl_sec"]):
            self.status = "cache"
            return hit["matches"]
        if now < float(self._st.get("next_allowed", 0)):
            self.status = "backoff"
            return None
        if self._st.get("unauthorized"):
            self.status = "unauthorized"
            return None
        self._st["next_allowed"] = now + float(self.c["min_interval_sec"])
        try:
            res = self.http(u, {"x-api-key": self.key}, float(self.c["timeout_sec"]))
        except (socket.timeout, TimeoutError):
            return self._fail("timeout", now)
        except (urllib.error.URLError, OSError) as ex:
            return self._fail("error", now, str(getattr(ex, "reason", ex)))
        if res.status == 200:
            try:
                body = json.loads(res.body.decode("utf-8"))
            except ValueError:
                return self._fail("error", now, "the reply wasn't JSON")
            matches = []
            for raw in body.get("match_history") or []:
                m = self.map_match(raw)
                if m:
                    matches.append(m)
            self._st.update(fails=0)
            self._cache = {ck: {"at": now, "matches": matches}}
            self._save("api-cache.json", self._cache)
            self._save("api-state.json", self._st)
            self.status = "hit" if matches else "miss"
            return matches
        if res.status == 429:
            reset = self._reset_at(res.headers, now)
            self._st["next_allowed"] = reset
            self._save("api-state.json", self._st)
            self.status = "backoff"
            print(f"[external_adapter] rate limited, next call in {int(reset - now)} s", file=sys.stderr)
            return None
        if res.status in (401, 403):
            self._st["unauthorized"] = True   # wrong or expired key: stop until the collector restarts
            self.status = "unauthorized"
            print("[external_adapter] the API key was refused (401/403); calls stop until restart", file=sys.stderr)
            return None
        if res.status == 404:
            self.status = "not_found"
            self._save("api-state.json", self._st)
            return None
        return self._fail("error", now, f"HTTP {res.status}")

    def _fail(self, status: str, now: float, why: str = "") -> None:
        n = int(self._st.get("fails", 0)) + 1
        wait = min(900.0, 30.0 * 2 ** (n - 1))
        self._st.update(fails=n, next_allowed=now + wait)
        self._save("api-state.json", self._st)
        self.status = status
        print(f"[external_adapter] {status}{': ' + why if why else ''}; next try in {int(wait)} s", file=sys.stderr)
        return None

    @staticmethod
    def _reset_at(h: dict, now: float) -> float:
        for k in ("x-ratelimit-reset", "retry-after"):
            v = h.get(k)
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            return f if f > 1e9 else now + f   # epoch seconds, or seconds from now
        return now + 60.0

    # ---- mapping: your row only
    def map_match(self, raw: dict) -> dict | None:
        mp = raw.get("match_player") or {}
        pu = str(mp.get("player_uid") or "").strip()
        ts = _num(raw.get("match_time_stamp"))
        dur = _num(raw.get("match_play_duration"))
        heroes = mp.get("player_hero") or []
        if isinstance(heroes, dict):
            heroes = [heroes]
        heroes = sorted((h for h in heroes if isinstance(h, dict) and h.get("hero_id") not in (None, "")),
                        key=lambda h: -(_num((h.get("play_time") or {}).get("raw")) or 0))
        win = mp.get("is_win")
        win = win.get("is_win") if isinstance(win, dict) else win
        modes = {str(k): v for k, v in (self.c.get("game_modes") or {}).items()}
        maps = {str(k): v for k, v in (self.c.get("maps") or {}).items()}
        gm = raw.get("game_mode_id")

        def tot(k):
            n = _num(mp.get(k))
            return int(n) if n is not None and n >= 0 else None

        def htot(k):
            vals = [_num(h.get(k)) for h in heroes]
            return int(round(sum(v for v in vals if v is not None))) if heroes and any(v is not None for v in vals) else None

        return {
            "uid_ok": pu == self.own_uid,
            "matchId": str(raw.get("match_uid") or "") or None,
            "endedAt": (ts + (dur or 0)) if ts else None,     # match_time_stamp is read as the start (epoch s)
            "durationSec": int(dur) if dur else None,
            "mode": modes.get(str(gm), f"game_mode {gm}" if gm is not None else "Other"),
            "map": maps.get(str(raw.get("match_map_id"))),
            "result": "win" if win is True else "loss" if win is False else None,
            "heroIds": [str(int(_num(h["hero_id"]))) if _num(h["hero_id"]) is not None else str(h["hero_id"]) for h in heroes],
            "kills": tot("kills"), "deaths": tot("deaths"), "assists": tot("assists"),
            "damageDealt": htot("total_hero_damage"), "damageTaken": htot("total_damage_taken"),
            "healingGiven": htot("total_hero_heal"),
        }

    def to_doc(self, m: dict) -> dict:
        me = {k: m[k] for k in ("kills", "deaths", "assists", "damageDealt", "damageTaken", "healingGiven")}
        conf = {"overall": 0.95, "frames": None, "fields": {}}
        return contract.build(
            source_name="timestream-collector", source_version=__version__, source_kind="other", method="api",
            confidence=conf, needs_review=False,
            ended_at=datetime.fromtimestamp(m["endedAt"], timezone.utc).astimezone(), mode=m["mode"],
            result=m["result"], hero_ids=m["heroIds"],
            match={"matchId": m["matchId"], "durationSec": m["durationSec"], "map": m["map"]}, me=me)

    # ---- adapter interface
    def poll(self) -> Iterable[tuple[str, dict]]:
        if not self.enabled:
            self.status = "disabled"
            return []
        matches = self.fetch()
        if not matches:
            return []
        since = float(self._st.get("since") or (self.clock() - float(self.c["backfill_hours"]) * 3600))
        out = []
        for m in sorted(matches, key=lambda m: m["endedAt"] or 0):
            if not m["endedAt"] or m["endedAt"] <= since:
                continue
            tag = "api-" + (re.sub(r"[^A-Za-z0-9_-]", "", str(m["matchId"] or ""))[:40] or str(int(m["endedAt"])))
            if not m["uid_ok"]:
                self._reject(tag, "match_player.player_uid isn't own_uid (a match about another account)", m)
                continue
            if not m["result"] or not m["heroIds"]:
                self._reject(tag, "the API match has no result or hero", m)
                continue
            try:
                doc = self.to_doc(m)
            except (ValueError, OverflowError, OSError) as ex:
                self._reject(tag, f"couldn't build the match: {ex}", m)
                continue
            self._docs[tag] = doc
            out.append((tag, doc))
        return out

    def committed(self, tag: str) -> None:
        doc = self._docs.pop(tag, None)
        if doc:
            ended = datetime.fromisoformat(doc["match"]["endedAt"]).timestamp()
            if ended > float(self._st.get("since") or 0):
                self._st["since"] = ended
                self._save("api-state.json", self._st)

    def skipped(self, tag: str, why: str) -> None:
        self.committed(tag)   # already in Timestream: move past it all the same

    def failed(self, tag: str, why: str) -> None:
        doc = self._docs.pop(tag, None)
        self._reject(tag, why, None)
        if doc is not None:
            (self.state_dir / "rejected" / f"{tag}.json").write_text(contract.dumps(doc), encoding="utf-8")

    def _reject(self, tag: str, why: str, mapped: dict | None) -> None:
        """state\\rejected\\: the mapped match (no player IDs in it) and the reason."""
        d = self.state_dir / "rejected"
        d.mkdir(parents=True, exist_ok=True)
        if mapped is not None:
            (d / f"{tag}.json").write_text(json.dumps(mapped, indent=1), encoding="utf-8")
        (d / f"{tag}.json.why.txt").write_text(why + "\n", encoding="utf-8")
        print(f"[external_adapter] {tag}: not sent, {why}", file=sys.stderr)


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None
