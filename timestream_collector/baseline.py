"""Your starting point, fetched once: your own past games, ranks and usual numbers, from rivalstracker and RivalsData.

  collector.py --import-me <your player ID>

About the one ID you typed, one time. After that nothing is asked again: the collector keeps everything up to
date from your own screen (state/rank.json and the matches it sends). `--again` fetches it once more, for another account.
- rivalstracker: your public profile page, one request (seasons, last 20 games, hero totals).
- RivalsData: your own match list and hero numbers of this season and the match list of the last one, a few requests a second apart. They said it is fine
  (user, 2026-12-24). It asks as what it is, a collector, and if they refuse once it stops there and goes on without them.

Only YOUR part is kept. Teammates, opponents, names, the MVP's ID and your own ID are dropped before anything is
saved; `who` is a fingerprint, only there to notice another account.

state/baseline.json: {v, at, who, seasons: {n: {...}}, games: [...], heroes: {ranked: {...}, quick: {...}}}
What it is for:
- games: Timestream takes the ones it lacks straight from this file (not through the inbox: 100 matches at once would each count as just played);
- seasons and games: the last known total, so that a rank read off the screen can be checked against it (fits);
- heroes: your usual numbers, so that a number read off the screen that can't be right is marked as unsure (doubtful).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, contract

URL = "https://rivalstracker.com/profile/{}"
RD = "https://api.rivalsdata.com"
RD_ASKS = 6           # requests at most: hero numbers and 5 pages of 20 games. On 2026-12-24 the tenth or so was refused (403)
RD_PAUSE = 1.0
FILE = "baseline.json"
HERO_NUMS = ("matches", "win", "kills", "deaths", "assists", "damage", "heal", "damage_taken", "mvp", "svp", "play_time")
ODD = 5.0             # this many times your usual rate can't be right
ODD_GAMES = 3         # ... when you have at least this many games on the hero
ODD_SURE = 0.5


class ImportFailed(ValueError):
    """The import can't be done; the message is for the user."""


def get(url: str) -> str:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": f"timestream-collector/{__version__}", "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read(8_000_000).decode("utf-8", "replace")


def post(path: str, body: dict) -> Any:
    """One RivalsData answer. Any refusal is an OSError (HTTPError is one)."""
    import urllib.request
    req = urllib.request.Request(RD + path, data=json.dumps(body).encode(), headers={
        "User-Agent": f"timestream-collector/{__version__}", "Accept": "application/json", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read(4_000_000).decode("utf-8"))


def who(uid: str) -> str:
    return hashlib.sha256(("timestream:" + uid).encode()).hexdigest()[:12]


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def parse_page(page: str, uid: str) -> dict:
    """The page's own data block -> seasons, games and hero totals of this one player. ImportFailed when it isn't there."""
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        d = json.loads(m.group(1)) if m else None
    except ValueError:
        d = None
    if not isinstance(d, list):
        raise ImportFailed("the page couldn't be read: rivalstracker may have changed it")

    def at(i):                                            # the block is one flat list; every value is a place in it
        return d[i] if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(d) else None

    def box(i) -> dict:
        x = at(i)
        return x if isinstance(x, dict) else {}

    root = next((x for x in d if isinstance(x, dict) and "match_history" in x and "heroes_ranked" in x), {})
    games = []
    for i in at(root.get("match_history")) or []:
        g = box(i)
        p = box(g.get("match_player"))
        if str(at(p.get("player_uid"))) != uid:           # not about this ID
            continue
        games.append(_game(at, box, g, p))
    seasons: dict[str, dict] = {}
    ranks = next((x for x in d if isinstance(x, dict) and "rank_game_season" in x), {})
    for k, i in box(ranks.get("rank_game_season")).items():
        if not re.fullmatch(r"1001\d{3}", k):             # 1001 = PC
            continue
        try:
            v = json.loads(at(i)) if isinstance(at(i), str) else {}
        except ValueError:
            continue
        if not isinstance(v, dict) or not (v.get("battle_count") or v.get("win_count")):
            continue
        seasons[str(int(k[4:]))] = {"games": v.get("battle_count"), "wins": v.get("win_count") or 0, "level": v.get("level"),
                                    "peakLevel": v.get("max_level"), "score": _num(v.get("rank_score")),
                                    "peakScore": _num(v.get("max_rank_score")), "at": v.get("update_time") or 0}
    heroes = {}
    for key, name in (("heroes_ranked", "ranked"), ("heroes_unranked", "quick")):
        heroes[name] = {h: {k: n for k in HERO_NUMS if (n := _num(at(box(i).get(k)))) is not None}
                        for h, i in box(root.get(key)).items() if contract.is_hero_id(h)}
    games = [g for g in games if g]
    if not games and not seasons:
        raise ImportFailed("nothing about this ID on the page: open your page on rivalstracker.com, press Update there, then try again")
    return {"seasons": seasons, "games": sorted(games, key=lambda g: g["t"]), "heroes": heroes}


def _game(at, box, g: dict, p: dict) -> dict | None:
    from .local_cv.board import from_match_id
    mid, t = at(g.get("match_uid")), _num(at(g.get("match_time_stamp")))       # the time it ended
    if not isinstance(mid, str) or not re.fullmatch(r"[\d_]{10,60}", mid) or not t:
        return None
    where, mode = from_match_id(mid)
    f = box(p.get("dynamic_fields"))
    hero, win = str(at(box(p.get("player_hero")).get("hero_id"))), at(p.get("is_win"))
    dur = _num(at(g.get("match_play_duration")))
    n = lambda k: int(v) if (v := _num(at(p.get(k)))) is not None and v >= 0 else None      # noqa: E731
    out = {"id": mid, "t": int(t), "map": where, "mode": mode or {1: "Quick Play", 2: "Competitive"}.get(at(g.get("game_mode_id")), "Other"),
           "result": {1: "win", 0: "loss"}.get(int(win)) if isinstance(win, (int, bool)) else None,
           "hero": hero if contract.is_hero_id(hero) else None, "dur": round(dur) if dur else None, "k": n("k"), "d": n("d"), "a": n("a")}
    score, add, level = (_num(at(f.get(k))) for k in ("new_score", "add_score", "new_level"))
    if score is not None and add is not None:             # ranked: your points. Quick Play: its own number, kept apart by mode
        out.update(score=round(score, 1), add=round(add, 1))
        if out["mode"] == "Competitive" and level:
            out["level"] = int(level)
    return out


def rivalsdata(uid: str, season: int, ask: Callable[[str, dict], Any] = post, pause: Callable[[float], None] = time.sleep) -> tuple[list, dict]:
    """(games, hero numbers) of your own ID, or what was there until they refused or something didn't fit."""
    games, heroes = [], {}
    try:
        left = RD_ASKS - 1
        heroes = _rd_heroes(ask("/player/stats/heroes", {"uid": int(uid), "season": season}))
        for sea in (season, season - 1):
            cursor = None
            while left > 0:
                left -= 1
                pause(RD_PAUSE)
                d = ask("/player/matches/cached", {"uid": int(uid), "season": sea, **({"cursor": cursor} if cursor else {})})
                rows = d.get("matches") or []
                games += [g for r in rows if isinstance(r, dict) and (g := _rd_game(r))]
                cursor = d.get("next_cursor")
                if not rows or not isinstance(cursor, str) or not cursor:
                    break
    except (OSError, ValueError, AttributeError, TypeError, KeyError) as ex:
        print(f"RivalsData: stopped after {len(games)} games ({type(ex).__name__} {getattr(ex, 'code', '')})", file=sys.stderr)
    return games, heroes


def _rd_game(r: dict) -> dict | None:
    from .local_cv.board import from_match_id, length_from_id
    mid, t = r.get("match_uid"), _num(r.get("timestamp"))
    if not isinstance(mid, str) or not re.fullmatch(r"[\d_]{10,60}", mid) or not t or not isinstance(r.get("is_win"), bool):
        return None
    where, mode = from_match_id(mid)
    n = lambda k: int(v) if (v := _num(r.get(k))) is not None and v >= 0 else None      # noqa: E731
    out = {"id": mid, "t": int(t), "map": where, "mode": mode or {1: "Quick Play", 2: "Competitive"}.get(r.get("game_mode_id"), "Other"),
           "result": "win" if r["is_win"] else "loss", "hero": str(r.get("hero_id")) if contract.is_hero_id(str(r.get("hero_id"))) else None,
           "dur": length_from_id(mid, t), "k": n("kills"), "d": n("deaths"), "a": n("assists")}
    score, add, level, place, team = _num(r.get("rank_score")), _num(r.get("score_change")), n("rank_level"), n("placement"), r.get("team_score")
    if score and add is not None:
        out.update(score=round(score, 1), add=round(add, 1))
        if out["mode"] == "Competitive" and level:
            out["level"] = level
    if r.get("is_mvp") is True or r.get("is_svp") is True:
        out["award"] = "MVP" if r.get("is_mvp") is True else "SVP"
    if place and place <= 12:
        out["place"] = place
    if isinstance(team, dict) and _num(team.get("player")) is not None and _num(team.get("opponent")) is not None:
        out["score_text"] = f"{int(team['player'])}-{int(team['opponent'])}"
    return out


def _rd_heroes(rows: Any) -> dict:
    """Totals in the same shape as rivalstracker's, from averages per game and per 10 minutes."""
    out: dict = {"ranked": {}, "quick": {}}
    for r in rows if isinstance(rows, list) else []:
        h = str(r.get("hero_id"))
        for key, name in (("competitive", "ranked"), ("quickplay", "quick")):
            p = r.get(key) or {}
            n, per, ten = _num(p.get("games")), p.get("per_game") or {}, p.get("per_10") or {}
            if not contract.is_hero_id(h) or not n:
                continue
            row = {"matches": n, "win": _num(p.get("wins")) or 0, "mvp": _num(p.get("mvps")) or 0, "svp": _num(p.get("svps")) or 0}
            for k, src in (("kills", "kills"), ("deaths", "deaths"), ("assists", "assists"), ("damage", "damage"), ("heal", "healing"),
                           ("blocked", "damage_blocked"), ("finals", "finals")):
                if (v := _num(per.get(src))) is not None:
                    row[k] = round(v * n, 1)
            k = max(("kills", "damage", "healing", "deaths"), key=lambda k: _num(ten.get(k)) or 0)
            if _num(ten.get(k)) and _num(per.get(k)):
                row["play_time"] = round(per[k] / ten[k] * 600 * n, 1)
            if (v := _num(p.get("accuracy"))) is not None:
                row["accuracy"] = v
            out[name][h] = row
    return out


def merge(b: dict, games: list, heroes: dict) -> dict:
    """rivalstracker's row leads (it has the length); RivalsData adds the games, awards, places and scores it lacks."""
    by = {g["id"]: g for g in games}
    for g in b["games"]:
        other = by.get(g["id"], {})
        by[g["id"]] = {**other, **{k: v for k, v in g.items() if v is not None or k not in other}}
    b["games"] = sorted(by.values(), key=lambda g: g["t"])
    for part, rows in heroes.items():
        mine = b["heroes"].setdefault(part, {})
        for h, r in rows.items():
            if r["matches"] >= mine.get(h, {}).get("matches", 0):
                mine[h] = r
    return b


def load(state_dir: Path) -> dict | None:
    try:
        d = json.loads((Path(state_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("v") == 1 else None


def run(uid: str, state_dir: Path, fetch: Callable[[str], str] = get, now: float | None = None, again: bool = False,
        ask: Callable[[str, dict], Any] | None = None, pause: Callable[[float], None] = time.sleep) -> tuple[dict, bool]:
    """(the baseline, fetched now). `ask` = post for RivalsData too. One time only: a second call for the same ID returns what is there, without a request."""
    uid = str(uid or "").strip()
    if not re.fullmatch(r"\d{5,12}", uid):
        raise ImportFailed("that isn't a player ID: it is the number under your name in the game's profile")
    old = load(state_dir)
    if old and old.get("who") == who(uid) and not again:
        return old, False
    try:
        page = fetch(URL.format(uid))
    except OSError as ex:                                 # URLError is one
        raise ImportFailed(f"rivalstracker didn't answer ({getattr(ex, 'reason', ex)}): try again later") from None
    b = {"v": 1, "at": round(now or time.time()), "who": who(uid), "from": ["rivalstracker"], **parse_page(page, uid)}
    season = max((int(n) for n in b["seasons"]), default=0)
    if ask and season:
        games, heroes = rivalsdata(uid, season, ask, pause)
        if games or heroes.get("ranked") or heroes.get("quick"):
            merge(b, games, heroes)["from"].append("RivalsData")
    p = Path(state_dir) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(FILE + ".tmp")
    tmp.write_text(json.dumps(b, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return b, True


def last_total(b: dict | None, readings: list | None = None) -> float | None:
    """Your newest known ranked total: from the screen readings, or the import when that is newer."""
    seen = [(r["t"], r["score"]) for r in readings or [] if _num(r.get("t")) and _num(r.get("score")) is not None]
    for g in (b or {}).get("games") or []:
        if g.get("mode") == "Competitive" and g.get("score") is not None:
            seen.append((g["t"], g["score"]))
    seen += [(s["at"], s["score"]) for s in ((b or {}).get("seasons") or {}).values() if s.get("score") and s.get("at")]
    return max(seen)[1] if seen else None


def doubtful(b: dict | None, hero: str | None, duration: float | None, stats: dict) -> list[str]:
    """The numbers of your line that are ODD times what you do on this hero: a digit too many, most likely."""
    if not b or not hero or not duration or duration < 180:
        return []
    rows = [r for part in (b.get("heroes") or {}).values() if (r := part.get(hero))]
    games, played = sum(r.get("matches", 0) for r in rows), sum(r.get("play_time", 0) for r in rows)
    if games < ODD_GAMES or played < 600:
        return []
    out = []
    for f, k, floor in (("damageDealt", "damage", 5000), ("healingGiven", "heal", 5000), ("kills", "kills", 10), ("deaths", "deaths", 5), ("assists", "assists", 15)):
        v, usual = stats.get(f), sum(r.get(k, 0) for r in rows) / played * duration
        if v is not None and v > max(floor, usual) * ODD:
            out.append(f)
    return out
