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
from itertools import permutations

import numpy as np

from .. import contract
from . import board as bd
from . import feed as fd
from . import live
from .heroart import MIN_DRAWING, HeroArt, detail, unit
from .parse import Word, norm

FIGHT_GAP, DOWN_SEC, ULT_SEC, WIN_BY, TEAM_SIZE = 15.0, 12.0, 8.0, 2, 6
DEAD_VIEW = 10.0                  # after your death the HUD shows somebody else's ult for up to about this long
LEARN_CONF = 0.6                  # a hero picture matched at least this well may name the same player's other picture
BODY_SEC = 4.0                    # after your death the HUD stays yours for about this long, then comes the replay of it
LOOK_SEC = 20.0                   # an unlabelled picture on the HUD this long is you; shorter, it was somebody you watched
SHORT_SEC = 15.0                  # a hero played shorter than this was only looked at
CHARGE_STEP = 3.0                 # keep at most one ult charge reading per this many seconds
TAB_NEAR = 16.0                   # two looks at Tab this close say when somebody died well enough (half of it either way)
TAB_OWN = 120.0                   # your own death: the HUD being gone in between says when, so the looks can be further apart
ROUND_RE = re.compile(r"ROUND(\d)COMPLETE")
MAX_KILLS, MAX_CHARGE = 1000, 1500


class MatchTracker:
    """Same life as live.LiveTracker (feed, take_proficiency, reset), for the current HUD."""

    def __init__(self, my_name: str = "", cfg: dict | None = None, art: HeroArt | None = None, abilities=None):
        self.my_name, self.cfg, self.art = my_name, cfg, art
        self.icons = abilities                         # abilityart.AbilityArt when the abilities behind your kills are wanted
        self._icons = {"icons": True} if abilities is not None else {}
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
        self.hud: list[tuple[float, int, str | None]] = []     # (t, 1 playing / -1 dead / 0 can't tell, your hero)
        self.down: list[float] = []                    # the respawn countdown was up
        self._far: list[tuple[np.ndarray, str | None]] = []   # looks match_far has seen, and what it said
        self.looks: list[np.ndarray] = []              # pictures of you no labelled one matched: "?0", "?1" ... until something names them
        self.names: dict[str, Counter] = {}
        self.tabs: list[tuple[float, list[dict], int | None]] = []      # every look at Tab: K / D / A of its twelve rows, and which is yours
        self._wrote: tuple[float, str, str | None, bool] | None = None     # a name the game wrote: when, hero, your look before, on Tab
        self._hi = 0
        self._up = False
        self.learned: list[tuple[str, str, np.ndarray]] = []
        self.clock = None                              # after finish: a moment -> seconds on the match clock

    def reset(self) -> None:
        self._clear()

    # ---- proficiency screen, unchanged from the older reader
    add_proficiency = live.LiveTracker.add_proficiency
    take_proficiency = live.LiveTracker.take_proficiency

    def note_hero(self, t: float, hid: str | None) -> None:
        if hid and (not self.heroes or self.heroes[-1][1] != hid):
            self.heroes.append((t, hid))

    def note_hud(self, t: float, kind: int, hid: str | None) -> None:
        """What the hero picture at the bottom left says. A hero counts once two readings in a row agree."""
        before = self._look()
        self.hud.append((t, kind, hid))
        if kind != 1:
            return
        if self._wrote and hid.startswith("?"):
            at, name, was, tab = self._wrote
            # Tab names who you are; the pick screen who you become, when its last name was read (so not the hero you left)
            if t - at <= (30 if tab else 12) and (was == hid if tab else was != hid and self.named(was) != name):
                self.names.setdefault(hid, Counter())[name] += 3 if tab else 1
        self._wrote = None
        if hid == before:
            self.note_hero(t, self.named(hid))

    def _look(self) -> str | None:
        return next((h for _t, k, h in reversed(self.hud) if k == 1), None)

    def named(self, hid: str | None) -> str | None:
        """A hero ID; None for a look nothing has named yet."""
        if hid and hid.startswith("?"):
            c = self.names.get(hid)
            return c.most_common(1)[0][0] if c else None
        return hid

    def wrote(self, t: float, hid: str | None, tab: bool) -> None:
        """The game wrote a hero's name: yours on Tab, or the one you're on in the hero pick screen."""
        if hid:
            self._wrote = (t, hid, self._look(), tab)

    def _new_look(self, px) -> str:
        a = bd.hud_look(px)
        u = unit(detail(a)[None])
        for i, b in enumerate(self.looks):
            if float((u @ unit(detail(b)[None]).T)[0, 0]) >= 0.8:
                return f"?{i}"
        self.looks.append(a)
        return f"?{len(self.looks) - 1}"

    def _settle_looks(self, last: str | None, inside) -> list[tuple[str, str, np.ndarray]]:
        """Names what is left (the look you ended on is the scoreboard's hero), puts the names in and gives back the pictures
        worth keeping. A look nothing named says nothing."""
        sec, _blank = self.played(inside)
        end = next((h for t, k, h in reversed(self.hud) if k == 1 and inside(t)), None)
        if last and end and end.startswith("?") and not self.names.get(end) and sec[end] >= LOOK_SEC:
            self.names[end] = Counter({last: 1})
        new = [("hud", self.named(f"?{i}"), a) for i, a in enumerate(self.looks) if self.named(f"?{i}") and sec[f"?{i}"] >= LOOK_SEC]
        self.hud = [(t, k, h if k != 1 else self.named(h)) if k != 1 or self.named(h) else (t, 0 if sec[h] >= LOOK_SEC else -1, None)
                    for t, k, h in self.hud]
        if any(h for _k, h, _a in new):          # the times of a hero named late
            seen, self.heroes = self.heroes, []
            for t, h in sorted([*seen, *((t, h) for t, k, h in self.hud if k == 1)], key=lambda x: x[0]):
                self.note_hero(t, h)
        return new

    def last_played(self) -> float | None:
        """When you were last seen playing a hero."""
        return next((t for t, k, _h in reversed(self.hud) if k == 1), None)

    def hero_at(self, t: float) -> str | None:
        hid = None
        for q, h in self.heroes:
            if hid is None or q <= t + 1:
                hid = h
        return hid

    def played(self, inside=lambda t: True) -> tuple[Counter, float]:
        """Seconds on each hero, and seconds nothing could be told."""
        out, blank = Counter(), 0.0
        for (ta, ka, ha), (tb, _k, _h) in zip(self.hud, self.hud[1:]):
            if inside(ta) and inside(tb):
                if ka == 1:
                    out[ha] += min(tb - ta, 6.0)
                elif ka == 0:
                    blank += min(tb - ta, 6.0)
        return out, blank

    def _my_heroes(self, last: str | None, kills: list, inside) -> list[str]:
        """Your heroes, the one you played longest first (the end scoreboard only shows the last one)."""
        sec, blank = self.played(inside)
        if sum(sec.values()) >= 60:
            order = [h for h, n in sec.most_common() if n >= SHORT_SEC or h == last]
            if last and last not in sec and blank > max(sec.values()):      # a look with no picture yet: only the scoreboard knew it
                order.insert(0, last)
        else:
            order = [last] if last else []
            order += [h for t, h in reversed(self.heroes) if inside(t)]
        order += [last] if last else []
        order += [h for h, n in Counter(k.by_hero for k, _a, _b, w in reversed(kills) if w == "kill" and k.by_hero).items() if n >= 2 and not sec]
        return list(dict.fromkeys(order))

    def _seconds(self, heroes: list[str], inside) -> dict[str, int]:
        """Seconds on each of your heroes, {} when too little of the match was watched to say how it was split."""
        sec, blank = self.played(inside)
        n = {h: round(sec[h]) for h in heroes if sec[h] >= 1}
        return n if sum(n.values()) >= 60 and blank <= sum(n.values()) and len(n) == len(heroes) else {}

    def _alone(self) -> list[tuple[float, int, str | None]]:
        """The HUD readings without a countdown seen just once: you're down for eight seconds or more, golden scenery isn't."""
        out = []
        for n, (t, k, h) in enumerate(self.hud):
            if t in self._down and not any(0 < abs(q - t) <= 9 for q in self.down):
                near = [x for x in (self.hud[n - 1] if n else None, self.hud[n + 1] if n + 1 < len(self.hud) else None) if x]
                if all(x[1] == 1 for x in near):
                    k, h = 0, None
            out.append((t, k, h))
        return out

    def _spells(self, inside) -> list[tuple[float, float, float]]:
        """Your deaths as the HUD shows them: (last seen alive, first seen gone, seen alive again). Only stretches in which
        the game showed you another player's HUD: a menu or Tab alone is no death."""
        out, up, off, dead = [], None, None, False
        self._down = set(self.down)
        for t, k, _h in self._alone():
            if k == 1:
                if dead and up is not None and inside(up) and off - up <= 12:
                    out.append((up, off, t))
                up, off, dead = t, None, False
            else:
                off = t if off is None else off
                dead = dead or k == -1
        if dead and up is not None and inside(up) and off - up <= 12:
            out.append((up, off, float("inf")))
        return out

    def _deaths(self, kills: list, own: int | None, most: int | None, inside) -> list:
        """Puts the kill feed and the HUD together: a row that isn't yours because you were plainly alive after it, a row that
        is because you were gone right then, and a death whose row nobody saw."""
        spells = self._spells(inside)
        out, taken = [], set()
        near = lambda k, s: s[0] - BODY_SEC - 4 <= k.t <= s[1] + 3   # noqa: E731

        def lived(t: float) -> bool:             # up all the time in which you'd have been dead
            after = [q for x, q, _h in self.hud if t + BODY_SEC + 1.5 < x <= t + 10]
            return len(after) >= 2 and all(q == 1 for q in after)
        for k, a, b, who in kills:
            if who == "death":
                n = next((i for i, s in enumerate(spells) if i not in taken and near(k, s)), None)
                if n is not None:
                    taken.add(n)
                elif k.row.mine != "death" and lived(k.t):
                    who, b = None, -1
            out.append((k, a, b, who))
        extra = []
        for i, s in enumerate(spells):
            if i in taken:
                continue
            # your hero at that moment (a teammate may have it by the end), else a victim nobody could name
            c = [(k.of_hero is None, abs(k.t - s[1] + BODY_SEC), n) for n, (k, _a, b, who) in enumerate(out)
                 if who is None and k.row.of_team == "ally" and near(k, s) and (k.of_hero == self.hero_at(k.t) if k.of_hero else b < 0)]
            if c:
                n = min(c)[2]
                k, a, _b, _w = out[n]
                k.of_hero = self.hero_at(k.t)
                out[n] = (k, a, own if own is not None else -1, "death")
            else:
                t = s[1] - BODY_SEC
                if any(s[1] - 0.1 <= q <= s[1] + 3 for q in self.down):       # the countdown comes up as you die
                    t = max((s[0] + s[1]) / 2, s[1] - 1.5)
                extra.append((fd.Kill(t, t, fd.Row(0, "enemy", "ally", None, None), None, self.hero_at(t)), -1, own if own is not None else -1, "death"))
        if most is not None:                     # the scoreboard counts them: never more than that
            extra = extra[:max(0, most - sum(1 for x in out if x[3] == "death"))]
        return out + extra

    # ---- the Tab scoreboard: who has a death more than at the last look
    def note_tab(self, t: float, b: bd.Board) -> None:
        if len(self.tabs) < 400:
            self.tabs.append((t, [dict(r.stats) for r in b.rows], b.own))

    def _tab_rows(self, kills: list, board: bd.Board, end: float) -> dict[int, int]:
        """Tab row -> end scoreboard row. Tab has its own order, so the last good look is laid over the final numbers: they can
        only have grown, and the deaths by as many as the kill feed showed since. A player it could be either way is left out."""
        look = next((x for x in reversed(self.tabs) if x[0] <= end + 3 and sum({"kills", "deaths", "assists"} <= set(r) for r in x[1]) >= 10), None)
        out: dict[int, int] = {}
        if look is None:
            return out
        t, rows, own = look
        since = Counter(b for k, _a, b, _w in kills if k.t > t)
        far = 1e6

        def cost(i: int, j: int) -> float:
            a, z = rows[i], board.rows[j].stats
            if (i == own) != (j == board.own) and own is not None:
                return far
            c = 0.0
            for f, w in (("deaths", 1.0), ("kills", 0.05), ("assists", 0.05)):
                if f not in a or f not in z:
                    c += 0.5
                elif z[f] < a[f]:
                    return far
                else:
                    c += w * (z[f] - a[f] - (since[j] if f == "deaths" else 0)) ** 2
            return c
        for off in (0, 6):
            m = [[cost(off + i, off + j) for j in range(6)] for i in range(6)]
            all_ = sorted((sum(m[i][p[i]] for i in range(6)), p) for p in permutations(range(6)))
            best, p = all_[0]
            if best >= far:
                continue
            for i in range(6):
                other = next((c for c, q in all_ if q[i] != p[i]), far)
                if other - best >= 1.0:
                    out[off + i] = off + p[i]
        return out

    def _tab_deaths(self, kills: list, board: bd.Board | None, own: int | None, t0: float, end: float) -> list:
        """The deaths the kill feed didn't show: a player has more of them at one look than at the one before, and the feed has
        fewer in between. A row whose victim nobody could name is theirs, else the death goes halfway between two near looks."""
        if board is None or not self.tabs:
            return kills
        out = list(kills)
        for i, j in self._tab_rows(kills, board, end).items():
            last = board.rows[j].stats.get("deaths")
            looks = [(t0, 0), *((t, r[i]["deaths"]) for t, r, _o in self.tabs if "deaths" in r[i] and t0 < t < end), *([(end, last)] if last is not None else [])]
            if last is not None:
                looks = [x for x in looks if x[1] <= last]
            # a misread digit doesn't fit its neighbours: neither of two that contradict each other counts
            bad = {n for a in range(len(looks) - 1) if looks[a][1] > looks[a + 1][1] for n in (a, a + 1)}
            looks = [x for n, x in enumerate(looks) if n not in bad]
            team = "ally" if j < 6 else "enemy"
            left = (last if last is not None else looks[-1][1] if looks else 0) - sum(1 for _k, _a, b, _w in out if b == j)
            for (ta, da), (tb, db) in zip(looks, looks[1:]):
                miss = min(left, db - da - sum(1 for k, _a, b, _w in out if b == j and ta - 1.5 < k.t <= tb + 1.5))
                if miss < 1:
                    continue
                who = "death" if j == own else None
                c = [n for n, (k, _a, b, w) in enumerate(out) if b < 0 and w is None and k.row.of_team == team and ta - 1.5 < k.t <= tb
                     and k.of_hero in (None, board.rows[j].hero_id, self.hero_at(k.t) if j == own else None)]
                if len(c) == miss:
                    for n in c:
                        k, a, _b, _w = out[n]
                        out[n] = (k, a, j, who)
                    left -= miss
                    continue
                t = self._gone(ta, tb) if j == own and tb - ta <= TAB_OWN else None
                if t is None and tb - ta <= TAB_NEAR:
                    t = (ta + tb) / 2
                if miss == 1 and t is not None:
                    k = fd.Kill(t, t, fd.Row(0, _OTHER[team], team, None, None), None, self.hero_at(t) if j == own else None)
                    k.tab = True
                    out.append((k, -1, j, who))
                    left -= 1
        return out

    def _gone(self, ta: float, tb: float) -> float | None:
        """When your own HUD went away for long enough to be dead, if that happened just once between two moments."""
        got, up = [], None
        for t, k, _h in self.hud:
            if k == 1:
                if up is not None and t - up >= 8 and ta <= up <= tb:
                    got.append(up)
                up = t
        if up is not None and ta <= up <= tb and self.hud[-1][0] - up >= 8:
            got.append(up)
        return got[0] if len(got) == 1 else None

    def feed(self, t: float, frame, words: list | None = None) -> None:
        if self.start is None:
            self.start = t
        elif t - self.last > 8.0:
            self.gaps.append((self.last, t))
        self.last = t
        ws = [w if isinstance(w, Word) else Word.of(w) for w in (words or [])]
        whose = self._rows(t, bd.pixels(frame), ws)
        m = ROUND_RE.search(norm("".join(w.text for w in ws)))
        if m:
            self.round_over(t, int(m.group(1)))
        if self.art is not None:
            px = bd.pixels(frame)
            kind, hid, _c = bd.read_hud(px, self.art)
            if kind == 0 and bd.read_ult(frame) is not None:      # the HUD is up, with a picture nobody has labelled
                kind, hid = 1, self._new_look(px)
            if bd.respawning(px):                                 # whoever's HUD that is, you're dead
                kind, hid = -1, None
                self.down.append(t)
            self.note_hud(t, kind, hid)
        if whose:                                                 # the ult box is another player's
            return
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
        self._rows(t, px, [w if isinstance(w, Word) else Word.of(w) for w in words])

    def _rows(self, t: float, px, ws: list) -> str | None:
        """The kill feed's rows into the tracker, as far as they are yours to count; back comes whose view this is (board.view)."""
        whose = bd.view(px)
        if whose != "replay":                    # the replay shows rows again, with the teams swapped
            rs = fd.rows(px, ws, self.art, **self._icons)
            if whose:                            # the white rows are those of the player you watch
                for r in rs:
                    r.mine = None
            self.kf.feed(t, rs)
        return whose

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
                    hit = named(k.row.of_text) or k.of_hero is not None and (k.of_hero == self.hero_at(k.t) if self.hud else k.of_hero in me) or any(fd.same_art(k.row.of_art, x) >= fd.SAME_ART for x in arts)
                if hit:
                    who, b = "death", own if own is not None else b
            out.append((k, a, b, who))
        return out

    def _breaks(self, end: float, duration: float, kills: list[float], many: int | None) -> list[tuple[float, float]]:
        """The breaks between rounds as (from, to). The match length leaves them out, so without them everything before the last
        break sits too early and the first minutes fall off. Your charge stands still in a break (in play it always rises):
        that is the sure sign. many = how many there were when the match ID says so; with fewer standstills than that (ult
        ready, no number to read) the longest stretches without a kill make up the rest. None = only what was seen."""
        if many == 0:
            return []
        n_max = many or 5
        since = end - duration - n_max * bd.ROUND_BREAK
        ch = [x for x in self._clean_charge() if since <= x[0] <= end]
        runs, i = [], 0
        while i < len(ch):
            j = i
            while j + 1 < len(ch) and ch[j + 1][1] == ch[i][1] and ch[j + 1][0] - ch[j][0] <= 25:
                j += 1
            a, b = ch[i][0], ch[j][0]
            if b - a >= 38 and not any(a + 8 < k < b - 3 for k in kills):
                runs.append((b - a, b))
            i = j + 1
        out = [(b - bd.ROUND_BREAK, b) for _n, b in sorted(runs, reverse=True)[:n_max]]
        if many and len(out) < many:
            ks = sorted(k for k in kills if since <= k <= end)
            for gap, a, b in sorted(((b - a, a, b) for a, b in zip(ks, ks[1:]) if b - a >= bd.ROUND_BREAK), reverse=True):
                x = ((a + b - bd.ROUND_BREAK) / 2, (a + b + bd.ROUND_BREAK) / 2)
                if len(out) < many and all(x[1] <= p or x[0] >= q for p, q in out):
                    out.append(x)
        return sorted(out)

    def finish(self, end: float | None = None, duration: float | None = None, board: bd.Board | None = None,
               my_hero: str | None = None, result: str | None = None, map_type: str | None = None, breaks: int | None = None) -> dict:
        """{"events": [...], "timeline": {...} or None, "heroes": [your hero IDs, longest played first],
        "seconds": {hero ID: seconds played}}.
        my_hero = the one on the end scoreboard; breaks = how many there were between rounds, when known (_breaks)."""
        known = end is not None and bool(duration)
        gone = self._breaks(end, duration, [k.t for k in self.kf.kills if not k.row.weak or k.seen > 1], breaks) if known else []
        t0 = (end - duration - len(gone) * bd.ROUND_BREAK) if known else (self.start or 0.0)
        stop = duration if known else (self.last or t0) - t0
        self.clock = lambda t: t - t0 - sum(min(max(t - a, 0.0), b - a) for a, b in gone)   # noqa: E731
        rel = lambda t: round(max(0.0, self.clock(t)), 1)   # noqa: E731
        inside = lambda t: not known or t0 - 3 <= t <= end + 5   # noqa: E731

        fresh = self._settle_looks(my_hero, inside)
        self._far_looks()
        me = {h for _t, h in self.heroes if inside(_t)} | ({my_hero} if my_hero else set())
        kills = fd.one_side([x for x in self.kf.settle(board) if inside(x[0].t)], board)
        for k, _a, _b in kills:
            if k.row.mine == "kill" and k.by_hero:
                me.add(k.by_hero)
        own = board.own if board else None
        most = board.rows[own].stats.get("deaths") if own is not None else None
        kills = self._deaths(self._mine(kills, board, me), own, most, inside)
        if known:
            kills = self._tab_deaths(kills, board, own, t0, end)
        kills = sorted(kills, key=lambda x: x[0].t)[:MAX_KILLS]
        heroes = self._my_heroes(my_hero, kills, inside)
        n_heroes: dict[int, Counter] = {}
        for k, a, b, who in kills:              # a row's own art fills in a hero the small picture didn't settle
            for i, f in ((a, "by_hero"), (b, "of_hero")):
                if i >= 0 and getattr(k, f):
                    n_heroes.setdefault(i, Counter())[getattr(k, f)] += 1
        for k, a, b, who in kills:
            for i, f, crop in ((a, "by_hero", k.row.by_art), (b, "of_hero", k.row.of_art)):
                if i >= 0 and not getattr(k, f) and board and board.rows[i].hero_id and (
                        len(n_heroes.get(i, {})) <= 1 or crop is None):
                    setattr(k, f, self.hero_at(k.t) or my_hero or board.rows[i].hero_id if board.rows[i].me else board.rows[i].hero_id)
        self.learned = fresh + (self._learn(kills, board, my_hero) if board else [])

        allies = [k.t for k, *_x in kills if k.row.of_team == "ally"]
        foes = [k.t for k, *_x in kills if k.row.of_team == "enemy"]
        alive = lambda ts, t: max(0, TEAM_SIZE - sum(1 for d in ts if d < t < d + DOWN_SEC))   # noqa: E731
        my_deaths = [k.t for k, _a, _b, w in kills if w == "death"]
        round_start = [t0] + ([b for _a, b in gone] or [v[1] for _n, v in sorted(self.rounds.items()) if inside(v[1])])

        ev: list[dict] = []
        for k, _a, _b, who in kills:
            if who == "kill":
                e = contract.kill_event(rel(k.t), k.of_hero)
                e["hint"] = {"src": "live_cv", "heroConf": round(k.of_conf, 2)}
                ev.append(e)
            elif who == "death":
                e = contract.death_event(rel(k.t), k.by_hero, us=alive(allies, k.t), them=alive(foes, k.t), life=self._life(k.t, my_deaths, round_start, known))
                e["hint"] = {"src": "tab" if k.tab else "live_cv", "heroConf": round(k.by_conf, 2)}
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
        return {"events": ev[:400], "heroes": heroes, "seconds": self._seconds(heroes, inside), "abilities": self._abilities(kills),
                "timeline": self._timeline(kills, groups, board, n_heroes, heroes, rel, t0, stop, known, result, map_type, my_deaths, gone)}

    def _abilities(self, kills: list) -> dict | None:
        """Which ability of yours made each final hit, and which of theirs got you. One the reader can't tell counts under name
        None, so the parts add up to the kills whose killer's hero is known."""
        if self.icons is None:
            return None
        out: dict = {}
        for who, key, team in (("kill", "finalHitsByAbility", "ally"), ("death", "deathsByAbility", "enemy")):
            n = Counter((k.by_hero, self.icons.match(k.bands, team, k.by_hero)[0]) for k, _a, _b, w in kills if w == who and k.by_hero)
            out[key] = [{"heroId": h, "name": a, "count": c} for (h, a), c in sorted(n.items(), key=lambda x: (-x[1], x[0][0], x[0][1] or "~"))]
        return {k: v for k, v in out.items() if v} or None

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

    def _timeline(self, kills, groups, board, n_heroes, heroes, rel, t0, stop, known, result, map_type, my_deaths, gone=()) -> dict | None:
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
            hid = r.hero_id
            hs = heroes if r.me and heroes else [h for h in ([hid] if hid else []) + [h for h, n in n_heroes.get(i, Counter()).most_common() if h != hid and n >= 2]]
            row = {"s": 1 if r.team == 0 else 0, "me": 1 if r.me else 0, "h": hs[:6]}
            for f, key in (("kills", "k"), ("deaths", "d"), ("assists", "a"), ("finalHits", "fh"), ("damageDealt", "dmg"),
                           ("healingGiven", "heal"), ("damageBlocked", "blk")):
                if f in r.stats:
                    row[key] = r.stats[f]
            row.update(fk=fk[i], fd=fd_[i], kw=kw[i])
            if bd.award(r, result):
                row["aw"] = bd.award(r, result)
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
        t1 = t0 + stop + sum(b - a for a, b in gone)     # the end of the match on the wall clock
        lit = [(t - 0.5 if k == "gone" else t, 100) for i, (t, k) in enumerate(self.ready) if i not in other]
        for t, p in sorted(self._clean_charge(my_deaths) + lit):
            if t < t0 - 3 or t > t1 + 3:
                continue
            if last and t - last[0] < CHARGE_STEP and abs(p - last[1]) < 25:
                continue
            charge.append([rel(t), p])
            last = (t, p)
        seen_from, seen_to = max(0.0, self.clock(self.start)), min(stop, self.clock(self.last or t0))
        gap = sum(max(0.0, self.clock(min(b, t1)) - self.clock(max(a, t0))) for a, b in self.gaps if b > t0 and a < t1)
        rounds = [{"at": 0.0}]
        for t in [a for a, _b in gone] or [v[1] for _n, v in sorted(self.rounds.items())]:
            if 0 < self.clock(t) < stop - 5:     # after the last round there is no next one
                rounds.append({"at": rel(t)})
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

    def _far_looks(self, most: int = 24) -> None:
        """Kill feed pictures nothing named, looked at once more for a row that was still sliding in (heroart.match_far). After the match, at most
        `most` different ones."""
        if self.art is None:
            return
        for k in self.kf.kills:
            for crop, at in ((k.row.by_art, "by_hero"), (k.row.of_art, "of_hero")):
                if crop is None or getattr(k, at) or np.std(crop) < MIN_DRAWING:
                    continue
                hid = next((h for x, h in self._far if fd.same_art(crop, x) >= 0.8), "")
                if hid == "" and len(self._far) < most:
                    hid = self.art.match_far(crop, fd.WIN_X, fd.WIN_Y)[0]
                    self._far.append((crop, hid))
                if hid:
                    setattr(k, at, hid)

    def unknown_art(self) -> list[np.ndarray]:
        """Portraits no labelled picture matched, one per look (state\\unknown_art\\ keeps them so you can label them)."""
        out: list[np.ndarray] = []
        for k in self.kf.kills:
            for crop, hid in ((k.row.by_art, k.by_hero), (k.row.of_art, k.of_hero)):
                if crop is not None and not hid and k.seen >= 2 and np.std(crop) >= MIN_DRAWING and not any(fd.same_art(crop, x) >= 0.5 for x in out):
                    out.append(crop)
        return out[:24]


_OTHER = {"ally": "enemy", "enemy": "ally"}


def _word(us: int, them: int) -> str:
    return "win" if us - them >= WIN_BY else "loss" if them - us >= WIN_BY else "even"
