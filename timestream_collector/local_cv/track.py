"""One match, from the frames seen while it ran: every kill as teams and heroes, your deaths and ults, your ult charge,
fights and rounds. At the end the scoreboard says which row each kill belongs to, and everything is counted from the
start of the match (when the scoreboard came up, minus the match length it prints).

No names: they are compared in memory while the match runs (kill feed rows and players are told apart by them) and
are gone after reset(). What comes out is hero IDs, times and scoreboard row numbers.

Rules shared with Timestream's own replay reader, so both kinds of match read the same: a fight is 2+ kills with gaps of
at most 15 s, won with 2 more kills than them; a player is down for 12 s after dying (the kill feed doesn't show the
respawn, so "alive" is an estimate); an ult counts team kills for 8 s."""
from __future__ import annotations

import re
from collections import Counter

import numpy as np

from .. import contract
from . import board as bd
from . import feed as fd
from . import live
from .heroart import HeroArt
from .parse import Word, norm

FIGHT_GAP, DOWN_SEC, ULT_SEC, WIN_BY, TEAM_SIZE = 15.0, 12.0, 8.0, 2, 6
DEAD_VIEW = 10.0                  # after your death the HUD shows somebody else's ult for up to about this long
LEARN_CONF = 0.6                  # a hero picture matched at least this well may name the same player's other picture
CHARGE_STEP = 3.0                 # keep at most one ult charge reading per this many seconds
ROUND_RE = re.compile(r"ROUND(\d)COMPLETE")
MAX_KILLS, MAX_CHARGE = 1000, 1500


class MatchTracker:
    """Same life as live.LiveTracker (feed, take_proficiency, reset), for the current HUD."""

    def __init__(self, my_name: str = "", cfg: dict | None = None, art: HeroArt | None = None):
        self.my_name, self.cfg, self.art = my_name, cfg, art
        self.c = {**live.DEFAULTS, **(cfg or {})}
        self.proficiency: list[dict] = []
        self._clear()

    def _clear(self) -> None:
        self.start: float | None = None
        self.last: float | None = None
        self.kf = fd.KillFeed(self.art)
        self.gaps: list[tuple[float, float]] = []      # stretches with nothing read (a pause, the game not in front)
        self.ready: list[tuple[float, str]] = []       # (t, "ready" / "gone" / "back")
        self.charge: list[tuple[float, int]] = []
        self.rounds: dict[int, list[float]] = {}       # n -> [first, last time "ROUND n COMPLETE" was up]
        self.heroes: list[tuple[float, str]] = []      # your hero as the game wrote it
        self._hi = 0
        self._up = False
        self.learned: list[tuple[str, str, np.ndarray]] = []

    def reset(self) -> None:
        self._clear()

    # ---- proficiency screen, unchanged from the older reader
    add_proficiency = live.LiveTracker.add_proficiency
    take_proficiency = live.LiveTracker.take_proficiency

    def note_hero(self, t: float, hid: str | None) -> None:
        if hid and (not self.heroes or self.heroes[-1][1] != hid):
            self.heroes.append((t, hid))

    def feed(self, t: float, frame, words: list | None = None) -> None:
        if self.start is None:
            self.start = t
        elif t - self.last > 8.0:
            self.gaps.append((self.last, t))
        self.last = t
        ws = [w if isinstance(w, Word) else Word.of(w) for w in (words or [])]
        self.kf.feed(t, fd.rows(bd.pixels(frame), ws, self.art))
        m = ROUND_RE.search(norm("".join(w.text for w in ws)))
        if m:
            self.round_over(t, int(m.group(1)))
        level, ready_at, _used = live.ult_level(frame, self.c)
        if level >= ready_at:
            self._hi += 1
            if self._hi == 2:
                self.ready.append((t, "back" if self._up else "ready"))
                self._up = True
        else:
            if self._hi >= 2:
                self.ready.append((t, "gone"))
            self._hi = 0
            p = bd.read_ult(frame)
            if p is not None:
                self.charge.append((t, p))

    def feed_only(self, t: float, px, words: list) -> None:
        """The kill feed alone, between two full polls (px: a frame-sized picture with only that corner filled in)."""
        self.kf.feed(t, fd.rows(px, [w if isinstance(w, Word) else Word.of(w) for w in words], self.art))

    def round_over(self, t: float, n: int) -> None:
        self.rounds.setdefault(n, [t, t])[1] = t

    # ------------------------------------------------------------------ at the end

    def _not_yours(self, deaths: list[float]) -> set[int]:
        """Which entries of self.ready belong to somebody else: while you're dead the game shows another player's ult
        box. A box that lights up just after you died, when your own charge was well short of full, isn't yours."""
        out: set[int] = set()
        for i, (t, kind) in enumerate(self.ready):
            d = max((d for d in deaths if d - 1 <= t <= d + DEAD_VIEW), default=None)
            if kind == "gone" or d is None:
                continue
            before = [p for q, p in self.charge if d - 30 <= q <= d]
            gone = self.ready[i + 1][0] if i + 1 < len(self.ready) else float("inf")
            if before and before[-1] < 90 and gone <= d + DEAD_VIEW + 4:
                out |= {i, i + 1}
        return out

    def _clean_charge(self, deaths: list[float] = ()) -> list[tuple[float, int]]:
        """Readings that a neighbour agrees with: one digit lost to a flash makes 56 a 6 for a single frame. The number
        on screen in the first seconds after your death is another player's."""
        c, out = [x for x in self.charge if not any(d + 1 < x[0] < d + 6 for d in deaths)], []
        for i, (t, p) in enumerate(c):
            near = [c[j] for j in (i - 1, i + 1) if 0 <= j < len(c) and abs(c[j][0] - t) <= 12]
            if any(abs(q - p) <= 15 for _t, q in near):
                out.append((t, p))
        return out

    def ults(self, deaths: list[float]) -> list[tuple[float, str]]:
        """(t, ready / used). The ready box also goes dark when you die, and comes back when you're up again: that is
        not a use. A use shows as a low charge afterwards."""
        ch = self._clean_charge(deaths)
        other = self._not_yours(deaths)
        ready = [x for i, x in enumerate(self.ready) if i not in other]
        out: list[tuple[float, str]] = []
        held = False
        for i, (t, kind) in enumerate(ready):
            if kind != "gone":
                if not held:
                    out.append((t, "ready"))
                held = True
                continue
            nxt = ready[i + 1][0] if i + 1 < len(ready) else float("inf")
            after = [p for q, p in ch if t <= q < min(nxt, t + 40)]
            died = any(-6 <= t - d <= 8 for d in deaths)
            if after and min(after[:2]) <= 60 and not (died and after[0] == 0 and self._swapped(t)):
                out.append((t, "used"))
                held = False
            elif not after and not ch and not died:       # a HUD whose number can't be read: the box alone says it
                out.append((t, "used"))
                held = False
        # pressed the moment it was full: the box was never seen lit
        for (ta, a), (tb, b) in zip(ch, ch[1:]):
            if a >= 90 and b <= 15 and tb - ta <= 12 and not any(abs(t - tb) <= 15 for t, _k in out if _k == "used") \
                    and not any(ta - 2 <= d <= tb for d in deaths):
                out.append((tb, "used"))
        return sorted(out)

    def _swapped(self, t: float) -> bool:
        return any(0 <= q - t <= 40 for q, _h in self.heroes[1:])

    def _mine(self, kills: list, board: bd.Board | None, me: set[str]) -> list[tuple]:
        """[(kill, killer row, victim row, "kill" / "death" / None)]: which are yours. Your kills are the rows the game
        paints white; your death has your picture on your team's side."""
        own = board.own if board else None
        arts = [k.row.by_art for k, _a, _b in kills if k.row.mine == "kill" and k.row.by_art is not None][:6]
        name = norm(self.my_name)
        named = lambda s: len(name) >= 3 and fd.alike(name, s, self.c["name_match"])   # noqa: E731
        out = []
        for k, a, b in kills:
            who = None
            if k.row.by_team == "ally" and (k.row.mine == "kill" or (own is not None and a == own) or (a < 0 and named(k.row.by_text))):
                who, a = "kill", own if own is not None else a
            elif k.row.of_team == "ally":
                hit = (own is not None and b == own) or k.row.mine == "death"
                if not hit and b < 0:
                    hit = named(k.row.of_text) or k.of_hero in me or any(fd.same_art(k.row.of_art, x) >= fd.SAME_ART for x in arts)
                if hit:
                    who, b = "death", own if own is not None else b
            out.append((k, a, b, who))
        return out

    def finish(self, end: float | None = None, duration: float | None = None, board: bd.Board | None = None,
               my_hero: str | None = None, result: str | None = None, map_type: str | None = None) -> dict:
        """{"events": [...], "timeline": {...} or None, "heroes": [your hero IDs, most recent first]}"""
        known = end is not None and bool(duration)
        t0 = (end - duration) if known else (self.start or 0.0)
        stop = duration if known else (self.last or t0) - t0
        rel = lambda t: round(max(0.0, t - t0), 1)   # noqa: E731
        inside = lambda t: not known or -3 <= t - t0 <= duration + 5   # noqa: E731

        me = {h for _t, h in self.heroes if inside(_t)} | ({my_hero} if my_hero else set())
        kills = [x for x in self.kf.settle(board) if inside(x[0].t)]
        for k, _a, _b in kills:
            if k.row.mine == "kill" and k.by_hero:
                me.add(k.by_hero)
        kills = sorted(self._mine(kills, board, me), key=lambda x: x[0].t)[:MAX_KILLS]
        n_heroes: dict[int, Counter] = {}
        for k, a, b, who in kills:              # a row's own art fills in a hero the small picture didn't settle
            for i, f in ((a, "by_hero"), (b, "of_hero")):
                if i >= 0 and getattr(k, f):
                    n_heroes.setdefault(i, Counter())[getattr(k, f)] += 1
        for k, a, b, who in kills:
            for i, f, crop in ((a, "by_hero", k.row.by_art), (b, "of_hero", k.row.of_art)):
                if i >= 0 and not getattr(k, f) and board and board.rows[i].hero_id and (
                        len(n_heroes.get(i, {})) <= 1 or crop is None):
                    setattr(k, f, my_hero if (board.rows[i].me and my_hero) else board.rows[i].hero_id)
        self.learned = self._learn(kills, board, my_hero) if board else []

        allies = [k.t for k, *_x in kills if k.row.of_team == "ally"]
        foes = [k.t for k, *_x in kills if k.row.of_team == "enemy"]
        alive = lambda ts, t: max(0, TEAM_SIZE - sum(1 for d in ts if d < t < d + DOWN_SEC))   # noqa: E731
        my_deaths = [k.t for k, _a, _b, w in kills if w == "death"]
        round_start = [t0] + [v[1] for _n, v in sorted(self.rounds.items()) if inside(v[1])]

        ev: list[dict] = []
        for k, _a, _b, who in kills:
            if who == "kill":
                e = contract.kill_event(rel(k.t), k.of_hero)
                e["hint"] = {"src": "live_cv", "heroConf": round(k.of_conf, 2)}
                ev.append(e)
            elif who == "death":
                e = contract.death_event(rel(k.t), k.by_hero, us=alive(allies, k.t), them=alive(foes, k.t), life=self._life(k.t, my_deaths, round_start, known))
                e["hint"] = {"src": "live_cv", "heroConf": round(k.by_conf, 2)}
                ev.append(e)
        for t, state in self.ults(my_deaths):
            if inside(t):
                ev.append(contract.ult_event(rel(t), state) if state == "ready" else contract.ult_event(
                    rel(t), state, team=sum(1 for q in foes if t <= q <= t + ULT_SEC), us=alive(allies, t), them=alive(foes, t)))
        groups = self._groups(kills, round_start)
        for g in groups:
            us, them = self._score(g)
            down = next((w for k, _a, _b, w in g if k.row.of_team == "ally"), None)
            ev.append(contract.fight_event(rel(g[0][0].t), rel(g[-1][0].t), _word(us, them), us=us, them=them,
                                           opened=1 if g[0][3] == "kill" else -1 if down == "death" else 0))
        ev.sort(key=lambda e: (e["at"], e["type"] != "fight"))
        heroes = [h for h in dict.fromkeys(([my_hero] if my_hero else []) + [h for _t, h in reversed(self.heroes) if inside(_t)]
                                           + [h for h, n in Counter(k.by_hero for k, _a, _b, w in reversed(kills)
                                                                    if w == "kill" and k.by_hero).items() if n >= 2])]
        return {"events": ev[:400], "heroes": heroes,
                "timeline": self._timeline(kills, groups, board, n_heroes, my_hero, rel, t0, stop, known, result, map_type, my_deaths)}

    def _life(self, t: float, deaths: list[float], round_start: list[float], known: bool) -> int | None:
        """Seconds alive before this death, or None when part of that time wasn't watched."""
        before = [d + DOWN_SEC for d in deaths if d < t] + [r for r in round_start if r < t and (known or r != round_start[0])]
        if not before:
            return None
        a = max(before)
        if a < self.start - 3 or any(x < t and y > a for x, y in self.gaps):
            return None
        return max(0, round(t - a))

    @staticmethod
    def _score(g: list) -> tuple[int, int]:
        us = sum(1 for k, *_x in g if k.row.of_team == "enemy")
        return us, len(g) - us

    @staticmethod
    def _groups(kills: list, round_start: list[float]) -> list[list]:
        out: list[list] = []
        rnd = lambda t: sum(1 for r in round_start if r <= t)   # noqa: E731
        for x in kills:
            if not out or x[0].t - out[-1][-1][0].t > FIGHT_GAP or rnd(x[0].t) != rnd(out[-1][0][0].t):
                out.append([])
            out[-1].append(x)
        return [g for g in out if len(g) > 1]

    def _timeline(self, kills, groups, board, n_heroes, my_hero, rel, t0, stop, known, result, map_type, my_deaths) -> dict | None:
        """Everything the match page needs beyond your own line (docs: README "timeline")."""
        if board is None or board.own is None or not known:
            return None                          # without the length nothing can be placed in the match
        fk, fd_, kw = Counter(), Counter(), Counter()
        for g in groups:
            us, them = self._score(g)
            k, a, b, _w = g[0]
            fk[a] += 1
            for lost, team in ((them - us >= WIN_BY, "ally"), (us - them >= WIN_BY, "enemy")):
                if lost:
                    first = next((x for x in g if x[0].row.of_team == team), None)
                    if first:
                        fd_[first[2]] += 1
                    for q in g:
                        if q[0].row.of_team == team:
                            kw[q[1]] += 1
        lob = []
        for i, r in enumerate(board.rows):
            hid = (my_hero if r.me else None) or r.hero_id
            hs = [h for h in ([hid] if hid else []) + [h for h, n in n_heroes.get(i, Counter()).most_common() if h != hid and n >= 2]]
            row = {"s": 1 if r.team == 0 else 0, "me": 1 if r.me else 0, "h": hs[:6]}
            for f, key in (("kills", "k"), ("deaths", "d"), ("assists", "a"), ("finalHits", "fh"), ("damageDealt", "dmg"),
                           ("healingGiven", "heal"), ("damageBlocked", "blk")):
                if f in r.stats:
                    row[key] = r.stats[f]
            row.update(fk=fk[i], fd=fd_[i], kw=kw[i])
            lob.append(row)
        order = sorted(range(len(lob)), key=lambda i: (-lob[i]["s"], -(lob[i].get("dmg", 0) + lob[i].get("heal", 0))))
        at = {old: new for new, old in enumerate(order)}
        me = board.rows[board.own].stats
        side = lambda team, f: [r.stats.get(f) for r in board.rows if r.team == team]   # noqa: E731
        tm: dict = {}
        for team, key in ((0, "us"), (1, "them")):
            if None not in side(team, "finalHits"):
                tm[key] = sum(side(team, "finalHits"))
        if tm.get("us") and {"kills", "assists"} <= set(me):
            tm["kp"] = min(100, round(100 * (me["kills"] + me["assists"]) / tm["us"]))
        for f, key in (("damageDealt", "dmg"), ("healingGiven", "heal")):
            if None not in side(0, f) and sum(side(0, f)) and f in me:
                tm[key] = round(100 * me[f] / sum(side(0, f)))
        charge, last = [], None
        other = self._not_yours(my_deaths)
        lit = [(t - 0.5 if k == "gone" else t, 100) for i, (t, k) in enumerate(self.ready) if i not in other]
        for t, p in sorted(self._clean_charge(my_deaths) + lit):
            if t < t0 - 3 or t > t0 + stop + 3:
                continue
            if last and t - last[0] < CHARGE_STEP and abs(p - last[1]) < 25:
                continue
            charge.append([rel(t), p])
            last = (t, p)
        seen_from, seen_to = max(0.0, self.start - t0), min(stop, (self.last or t0) - t0)
        gap = sum(max(0.0, min(b, t0 + stop) - max(a, t0)) for a, b in self.gaps)
        rounds = [{"at": 0.0}]
        for n, v in sorted(self.rounds.items()):
            if 0 < v[1] - t0 < stop - 5:         # after the last round there is no next one
                rounds.append({"at": rel(v[1])})
        if map_type == "Domination" and result in ("win", "loss") and len(rounds) > 1:    # one round = the others weren't seen
            rounds[-1]["w"] = 1 if result == "win" else 0      # the last round decides that mode
        row = lambda i: at[i] if i >= 0 else -1   # noqa: E731
        return {
            "v": 1, "lob": [lob[i] for i in order],
            "kl": [[rel(k.t), 1 if k.row.of_team == "enemy" else -1, row(a), row(b), k.by_hero or "", k.of_hero or ""] for k, a, b, _w in kills],
            "ft": [dict(s=rel(g[0][0].t), e=rel(g[-1][0].t), us=self._score(g)[0], th=self._score(g)[1],
                        w={"win": 1, "loss": 0}.get(_word(*self._score(g)), -1)) for g in groups],
            "uc": charge[:MAX_CHARGE], "tm": tm, "rounds": rounds,
            "seen": {"from": round(seen_from, 1), "to": round(max(seen_from, seen_to), 1), "gap": round(gap, 1),
                     "kills": len(kills), "of": (tm["us"] + tm["them"]) if {"us", "them"} <= set(tm) else None}}

    @staticmethod
    def _learn(kills: list, board, my_hero: str | None) -> list[tuple[str, str, np.ndarray]]:
        """New looks this match put a name to: ("strip" or "feed", hero ID, picture). The scoreboard's picture and the kill
        feed's are the same drawing, so a skin known in one place names it in the other. Only when a player was one hero
        all match (a swap would teach the wrong one) and the two places agree on that player at least twice."""
        out: list[tuple[str, str, np.ndarray]] = []
        for i, r in enumerate(board.rows):
            seen = [(h, c, crop) for k, a, b, _w in kills for j, h, c, crop in (
                (a, k.by_hero, k.by_conf, k.row.by_art), (b, k.of_hero, k.of_conf, k.row.of_art)) if j == i and crop is not None]
            sure = Counter(h for h, c, _x in seen if h and c >= LEARN_CONF)
            hid = r.hero_id or (my_hero if r.me else None) or (sure.most_common(1)[0][0] if sure else None)
            if not hid or set(sure) - {hid} or r.strip is None or r.twin:
                continue
            if not r.hero_id and sure[hid] >= 2:
                out.append(("strip", hid, r.strip))
            elif r.hero_id and r.hero_conf >= LEARN_CONF:
                new = [x for _h, c, x in seen if c < LEARN_CONF and fd.feed_vs_strips(x, [r.strip], fd.WIN_X, fd.WIN_Y)[0] >= 0.6]
                if len(new) >= 2:
                    out.append(("feed", hid, new[0]))
        return out

    def unknown_art(self) -> list[np.ndarray]:
        """Portraits no labelled picture matched, one per look (state\\unknown_art\\ keeps them so you can label them)."""
        out: list[np.ndarray] = []
        for k in self.kf.kills:
            for crop, hid in ((k.row.by_art, k.by_hero), (k.row.of_art, k.of_hero)):
                if crop is not None and not hid and k.seen >= 2 and not any(fd.same_art(crop, x) >= 0.5 for x in out):
                    out.append(crop)
        return out[:24]


def _word(us: int, them: int) -> str:
    return "win" if us - them >= WIN_BY else "loss" if them - us >= WIN_BY else "even"
