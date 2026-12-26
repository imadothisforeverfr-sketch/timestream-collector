"""match-ingest.v1: build and check files the way Timestream's inbox watcher does.

The checks mirror Timestream's docs/INGEST_CONTRACT.md ("Validation") so a file this tool
writes is never sent to inbox\\rejected. Nothing here imports or touches Timestream's code.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

SCHEMA = "match-ingest.v1"
MAX_BYTES = 512 * 1024
KINDS = ("screen-capture", "manual", "replay-review", "other")          # Timestream 2.0.1 before the update
MODES = ("Quick Play", "Competitive", "Other")
# confirmed by the main Timestream session on 2026-12-18 (INGEST_CONTRACT.md "Enum values")
CONFIRMED_KINDS = ("screen-capture", "ocr", "manual", "replay-review", "external_adapter", "other")
CONFIRMED_MODES = ("Quick Play", "Competitive", "18v18", "Other")
OCR_KIND = "ocr"
API_KIND = "external_adapter"
RESULTS = ("win", "loss", "draw")
ROLES = ("Vanguard", "Duelist", "Strategist")
EARLIEST = datetime(2024, 12, 1, tzinfo=timezone.utc)

# every "me" stat; any of them may be None ("this source doesn't know", never 0)
ME_INTS = ("kills", "deaths", "assists", "finalHits", "damageDealt", "damageTaken",
           "damageBlocked", "healingGiven", "healingReceived", "damageBoostReceived",
           "rankPointsDelta")
# own-source-only (contract 2.0.2): filled ONLY when your own source really returns your own value (your own
# match detail screen, or the opt-in external adapter's reply about you); otherwise None, never 0.
# No adapter in this tool has such a source yet, so all of them leave these None.
OWN_SOURCE_ONLY = ("healingReceived", "damageBoostReceived", "abilities")
SERVER_ONLY = OWN_SOURCE_ONLY   # the pre-2.0.2 name, kept for older callers
# who-killed-whom goes in kill / death events (hero IDs only); Timestream never reads me.killMatrix
RETIRED_ME = ("killMatrix",)
EVENT_TYPES = ("kill", "death", "assist", "ult", "round", "objective", "note", "fight")
# the only data keys each event may carry: no names (yours or anyone's), no IDs other than hero IDs
EVENT_DATA_KEYS = {
    "kill": ("victimHeroId", "byMe"), "death": ("killerHeroId", "cause", "us", "them", "life"),
    "ult": ("state", "team", "us", "them"),
    "round": ("n", "result"), "objective": ("text",), "note": ("text",), "fight": ("end", "result", "us", "them", "open"),
}
# "timeline": what the scoreboard and the kill feed say about the whole match, as teams, hero IDs and row numbers.
# Shapes and limits are Timestream's own saved-match keys (lob, kl, ft, uc, tm, rounds); check_timeline() has the rules.
TIMELINE_KEYS = ("v", "lob", "kl", "ft", "uc", "tm", "rounds", "seen")
LOB_KEYS = ("s", "me", "h", "k", "d", "a", "fh", "dmg", "heal", "blk", "fk", "fd", "kw", "aw")
FIGHT_RESULTS = ("win", "loss", "even")
DEATH_CAUSES = ("picked first", "staggered", "traded", "enemy ult", "out of position", "caught alone", "no escape")
PROF_KEYS = ("heroId", "level", "points", "pointsToNext")
MAX_PROF_ROWS = 60
# opt-in extras about you (enrich.py), left out when unknown: me.<field> = [{the keys here, ..., a whole number}]
EXTRA_ME = {"finalHitsByAbility": ("heroId", "name", "count"), "deathsByAbility": ("heroId", "name", "count"),
            "healingReceivedBySource": ("heroId", "healing"), "damageByEnemy": ("heroId", "damage"),
            "damageByAbility": ("name", "damage")}
UID_KEYS = ("uid", "playerid", "player_id", "player_uid")


def is_uid_key(k: str) -> bool:
    """Timestream's rule: uid, playerId, player_id and anything ending in "uid" (player_uid, mvp_uid ...)."""
    k = str(k).lower()
    return k in ("playerid", "player_id") or k.endswith("uid")


LOBBY_KEYS = ("team", "isMe", "name", "heroIds", "kills", "deaths", "assists",
              "damageDealt", "healingGiven", "damageBlocked", "award")
METHODS = ("ocr", "api", "manual", "sample", "other")   # extra source.method: how the numbers were read
POS_SPACES = ("picture", "minimap")
# How 18v18 ("Lord farming") goes in. One place to change once Timestream's validator lists its own name for it.
GRIND_MODE = "Other"
GRIND_MODE_NAME = "18v18"


class ContractError(ValueError):
    pass


def normalize_mode(raw: Any) -> tuple[str, str | None]:
    """Game mode text -> (contract mode, modeName).

    Timestream 2.0.1's inbox only accepts Quick Play / Competitive / Other. 18v18 goes in as
    "Other" (already outside streaks, Tilt Guard and sessions) with modeName "18v18", an extra
    field v1 readers ignore and Timestream's own "mode says 18v18" rule can pick up later.
    """
    s = str(raw or "").strip()
    u = re.sub(r"\s+", " ", s.upper())
    if re.search(r"\b18\s*(V|VS|X)\.?\s*18\b", u):
        return GRIND_MODE, GRIND_MODE_NAME
    if s in MODES:
        return s, None
    if "COMPETITIVE" in u or "RANKED" in u:
        return "Competitive", None
    if "QUICK" in u:
        return "Quick Play", None
    return "Other", (s[:40] or None)


def blank_me() -> dict[str, Any]:
    me: dict[str, Any] = {"heroIds": [], "role": None}
    for k in ME_INTS:
        me[k] = None
    me["accuracy"] = None
    me["abilities"] = None
    return me


def is_hero_id(v: Any) -> bool:
    return isinstance(v, str) and len(v) == 4 and v.isdigit()


def kill_event(at: float, victim_hero_id: str | None = None, pos: dict | None = None) -> dict:
    """A kill you made. Hero ID only: the victim's name never leaves this tool."""
    e = {"at": round(float(at), 1), "type": "kill",
         "data": {"victimHeroId": victim_hero_id if is_hero_id(victim_hero_id) else None, "byMe": True}}
    if pos:
        e["pos"] = pos
    return e


def _opt(d: dict, **kw: Any) -> dict:
    """The facts a reader knows; the ones it doesn't stay out (never 0)."""
    d.update({k: v for k, v in kw.items() if v is not None})
    return d


def death_event(at: float, killer_hero_id: str | None = None, cause: str | None = None, pos: dict | None = None,
                us: int | None = None, them: int | None = None, life: float | None = None) -> dict:
    """You died. Hero ID only: the killer's name never leaves this tool. us / them = players alive on each side just
    before it (you included), life = seconds you had been alive."""
    e = {"at": round(float(at), 1), "type": "death",
         "data": _opt({"killerHeroId": killer_hero_id if is_hero_id(killer_hero_id) else None,
                       "cause": cause if cause in DEATH_CAUSES else None}, us=us, them=them, life=life)}
    if pos:
        e["pos"] = pos
    return e


def ult_event(at: float, state: str, team: int | None = None, us: int | None = None, them: int | None = None) -> dict:
    """Your ult is ready / was used; team = your team's kills while it ran."""
    return {"at": round(float(at), 1), "type": "ult", "data": _opt({"state": state}, team=team, us=us, them=them)}


def fight_event(start: float, end: float, result: str, us: int | None = None, them: int | None = None,
                opened: int | None = None) -> dict:
    """us / them = kills by each side; opened = 1 your kill was the first, -1 you were the first down on your team."""
    return {"at": round(float(start), 1), "type": "fight",
            "data": _opt({"end": round(float(end), 1), "result": result}, us=us, them=them, open=opened)}


def clean_proficiency(rows: Any) -> tuple[list[dict], int]:
    """Timestream's rule for proficiency rows: keep the ones that fit, skip (never reject) the rest.
    Returns (good rows, skipped count). A row fits with a 4-digit heroId, a whole level 1..999,
    points null or >= 0; pointsToNext that isn't a number >= 0 becomes null."""
    good, skipped = [], 0
    for r in (rows if isinstance(rows, list) else [])[:MAX_PROF_ROWS]:
        if not isinstance(r, dict) or not is_hero_id(r.get("heroId")) or not _int(r.get("level")) or not 1 <= r["level"] <= 999:
            skipped += 1
            continue
        pts = r.get("points")
        if pts is not None and (not _num(pts) or pts < 0):
            skipped += 1
            continue
        nx = r.get("pointsToNext")
        good.append({"heroId": r["heroId"], "level": int(r["level"]),
                     "points": int(pts) if _int(pts) else pts,
                     "pointsToNext": (int(nx) if _int(nx) else nx) if _num(nx) and nx >= 0 else None})
    return good, skipped


def build(*, source_name: str, source_kind: str, ended_at: datetime, mode: str, result: str,
          hero_ids: list[str], source_version: str | None = None, match: dict | None = None,
          me: dict | None = None, lobby: list | None = None, events: list | None = None,
          method: str | None = None, confidence: dict | None = None, needs_review: bool | None = None,
          proficiency: list | None = None, timeline: dict | None = None) -> dict:
    """Assemble a match-ingest.v1 document. Unknown stats stay None. Lobby rows lose any UID.
    `mode` may be any game mode text ("18v18", "Quick Match"...): normalize_mode() maps it."""
    if ended_at.tzinfo is None:
        ended_at = ended_at.astimezone()  # local offset, as the contract wants
    cmode, mode_name = normalize_mode(mode)
    m = {"matchId": None, "replayId": None, "endedAt": ended_at.isoformat(timespec="seconds"),
         "durationSec": None, "mode": cmode, "map": None, "result": result, "score": None}
    if mode_name:
        m["modeName"] = mode_name
    m.update({k: v for k, v in (match or {}).items() if k not in ("endedAt", "mode", "result")})
    me_full = blank_me()
    me_full.update({k: v for k, v in (me or {}).items() if not is_uid_key(k) and k not in RETIRED_ME})
    me_full["heroIds"] = list(hero_ids)
    src: dict[str, Any] = {"name": source_name, "kind": source_kind}
    if source_version:
        src["version"] = source_version
    if method:
        src["method"] = method
    if confidence:   # the contract's source.confidence is one number 0..1; per-field detail rides alongside
        src["confidence"] = round(float(confidence.get("overall") or 0.0), 2)
        detail = {k: v for k, v in confidence.items() if k != "overall"}
        if any(v not in (None, {}) for v in detail.values()):
            src["confidenceDetail"] = detail
    if needs_review is not None:
        src["needs_review"] = bool(needs_review)
    doc: dict[str, Any] = {"schema": SCHEMA, "source": src, "match": m, "me": me_full}
    if lobby:
        doc["lobby"] = [strip_ids(row) for row in lobby]
    if events:
        doc["events"] = events
    rows, _skipped = clean_proficiency(proficiency)
    if rows:
        doc["proficiency"] = rows
    if timeline:
        doc["timeline"] = timeline
    return doc


def strip_ids(row: dict) -> dict:
    """Keep only the lobby fields the contract lists: other players' UIDs never leave this tool."""
    return {k: row.get(k) for k in LOBBY_KEYS if k in row}


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float("inf"), float("-inf"))


def _int(v: Any) -> bool:
    return _num(v) and float(v).is_integer()


def _find_uid(o: Any, path: str = "", top: bool = True) -> str:
    if isinstance(o, dict):
        for k, v in o.items():
            if top and k == "me":
                continue
            p = f"{path}.{k}" if path else k
            if is_uid_key(k) and v not in (None, ""):
                return p
            f = _find_uid(v, p, False)
            if f:
                return f
    elif isinstance(o, list):
        for i, v in enumerate(o):
            f = _find_uid(v, f"{path}[{i}]", False)
            if f:
                return f
    return ""


def check_extras(me: dict) -> None:
    for f, ks in EXTRA_ME.items():
        rows = me.get(f)
        if rows is None:
            continue
        if not isinstance(rows, list) or len(rows) > 60:
            raise ContractError(f"me.{f} must be a list of at most 60 rows")
        for r in rows:
            if not isinstance(r, dict) or set(r) != set(ks):
                raise ContractError(f"me.{f} rows carry exactly " + ", ".join(ks))
            if "heroId" in ks and not is_hero_id(r["heroId"]):
                raise ContractError(f"me.{f}: heroId must be a 4-digit hero ID")
            if "name" in ks and not (r["name"] is None or isinstance(r["name"], str) and 1 <= len(r["name"]) <= 60):
                raise ContractError(f"me.{f}: name must be 1-60 characters or null")
            if not _int(r[ks[-1]]) or r[ks[-1]] < 0:
                raise ContractError(f"me.{f}: {ks[-1]} must be a whole number >= 0")


def validate(doc: Any, now: datetime | None = None, modes: tuple = MODES, kinds: tuple = KINDS) -> None:
    """Raise ContractError with the same reason Timestream would put in .why.txt.
    `modes` / `kinds` widen only when compat.Profile says Timestream's validator accepts more."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(doc, dict):
        raise ContractError("not a JSON object")
    if doc.get("schema") != SCHEMA:
        raise ContractError(f'schema must be "{SCHEMA}"')
    src = doc.get("source") if isinstance(doc.get("source"), dict) else {}
    name = src.get("name") if isinstance(src.get("name"), str) else ""
    if not 1 <= len(name) <= 40:
        raise ContractError("source.name is missing (1-40 characters)")
    if src.get("kind") not in kinds:
        raise ContractError("source.kind must be one of " + ", ".join(kinds))
    if src.get("method") is not None and src["method"] not in METHODS:
        raise ContractError("source.method must be one of " + ", ".join(METHODS))
    conf = src.get("confidence")
    if conf is not None and (not _num(conf) or not 0 <= conf <= 1):
        raise ContractError("source.confidence must be a number 0..1 or null")
    if src.get("needs_review") is not None and not isinstance(src["needs_review"], bool):
        raise ContractError("source.needs_review must be true, false or null")
    det = src.get("confidenceDetail")
    if det is not None:
        if not isinstance(det, dict):
            raise ContractError("source.confidenceDetail must be an object")
        for k, v in (det.get("fields") or {}).items():
            if v is not None and (not _num(v) or not 0 <= v <= 1):
                raise ContractError(f"source.confidenceDetail.fields.{k} must be 0..1")
    m = doc.get("match")
    if not isinstance(m, dict):
        raise ContractError("match is missing")
    try:
        ended = datetime.fromisoformat(str(m.get("endedAt")))
    except ValueError:
        raise ContractError("match.endedAt is missing or not ISO 8601") from None
    if ended.tzinfo is None:
        raise ContractError("match.endedAt needs a UTC offset")
    if ended > now + timedelta(minutes=10) or ended < EARLIEST:
        raise ContractError("match.endedAt is out of range")
    if m.get("mode") not in modes:
        raise ContractError("match.mode must be one of " + ", ".join(modes))
    mn = m.get("modeName")
    if mn is not None and not (isinstance(mn, str) and 1 <= len(mn) <= 40):
        raise ContractError("match.modeName must be 1-40 characters or null")
    if m.get("result") not in RESULTS:
        raise ContractError("match.result must be win, loss or draw")
    d = m.get("durationSec")
    if d is not None and (not _num(d) or d < 0):
        raise ContractError("match.durationSec must be a number >= 0")
    if m.get("replayId") is not None and not (isinstance(m["replayId"], str) and m["replayId"].isdigit()):
        raise ContractError("match.replayId must be digits only")
    bans = m.get("bans")
    if bans is not None and (not isinstance(bans, list) or len(bans) > 12 or len(set(map(str, bans))) != len(bans)
                             or any(not is_hero_id(h) for h in bans)):
        raise ContractError("match.bans must be up to 12 different 4-digit hero IDs")
    me = doc.get("me")
    if not isinstance(me, dict):
        raise ContractError("me is missing")
    hs = me.get("heroIds")
    if not isinstance(hs, list) or not hs or any(not (isinstance(h, str) and len(h) == 4 and h.isdigit()) for h in hs):
        raise ContractError("me.heroIds needs at least one 4-digit hero ID")
    sec = me.get("heroSeconds")
    if sec is not None and (not isinstance(sec, dict) or any(h not in hs or not _num(v) or v < 0 for h, v in sec.items())):
        raise ContractError("me.heroSeconds must be seconds for heroes in me.heroIds")
    for k in ME_INTS:
        v = me.get(k)
        if v is not None and (not _int(v) or (v < 0 and k != "rankPointsDelta")):
            raise ContractError(f"me.{k} must be a whole number >= 0 or null")
    check_extras(me)
    ab = me.get("abilities")
    if ab is not None:
        if not isinstance(ab, list):
            raise ContractError("me.abilities must be a list or null")
        for i, row in enumerate(ab):
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise ContractError(f"me.abilities[{i}] needs a name")
            for k in ("uses", "damage", "healing"):
                if row.get(k) is not None and (not _int(row[k]) or row[k] < 0):
                    raise ContractError(f"me.abilities[{i}].{k} must be a whole number >= 0 or null")
    if me.get("role") is not None and me["role"] not in ROLES:
        raise ContractError("me.role must be Vanguard, Duelist, Strategist or null")
    acc = me.get("accuracy")
    if acc is not None and (not _num(acc) or not 0 <= acc <= 100):
        raise ContractError("me.accuracy must be 0-100 or null")
    uid_at = _find_uid(doc)
    if uid_at:
        raise ContractError(f"{uid_at}: other players' IDs aren't accepted")
    # stricter than Timestream (which allows your own uid in "me"): this tool never sends any player ID
    for k, v in me.items():
        if is_uid_key(k) and v not in (None, ""):
            raise ContractError(f"me.{k}: this collector never sends player IDs")
    if me.get("killMatrix") is not None:   # Timestream ignores it: who-killed-whom goes in kill / death events
        raise ContractError("me.killMatrix isn't read by Timestream: send kill / death events with hero IDs instead")
    lobby = doc.get("lobby")
    if lobby is not None and not isinstance(lobby, list):
        raise ContractError("lobby must be a list")
    if lobby and len(lobby) > 12:
        raise ContractError("lobby has more than 12 rows")
    for i, row in enumerate(lobby or []):
        if not isinstance(row, dict):
            raise ContractError(f"lobby[{i}] must be an object")
        if row.get("team") not in (0, 1) or isinstance(row.get("team"), bool):
            raise ContractError(f"lobby[{i}].team must be 0 or 1")
        for k in ("kills", "deaths", "assists", "damageDealt", "healingGiven", "damageBlocked"):
            if row.get(k) is not None and (not _int(row[k]) or row[k] < 0):
                raise ContractError(f"lobby[{i}].{k} must be a whole number >= 0 or null")
        if row.get("award") not in (None, "MVP", "SVP"):
            raise ContractError(f"lobby[{i}].award must be MVP, SVP or null")
    ev = doc.get("events")
    if ev is not None and not isinstance(ev, list):
        raise ContractError("events must be a list")
    if ev and len(ev) > 500:
        raise ContractError("more than 500 events")
    for e in ev or []:
        if not isinstance(e, dict) or not _num(e.get("at")) or e["at"] < 0 or not isinstance(e.get("type"), str) or not e["type"]:
            raise ContractError('each event needs "at" (seconds >= 0) and "type"')
        if e["type"] == "note" and len(str((e.get("data") or {}).get("text", ""))) > 160:
            raise ContractError("note events are at most 160 characters")
        _check_event_data(e)
        pos = e.get("pos")
        if pos is not None:
            if not isinstance(pos, dict) or not all(_num(pos.get(a)) and 0 <= pos[a] <= 1 for a in ("x", "y")):
                raise ContractError("events[].pos needs numeric x and y between 0 and 1")
            if pos.get("space") not in (None, "", *POS_SPACES):
                raise ContractError('events[].pos.space must be "picture" or "minimap"')
    prof = doc.get("proficiency")
    if prof is not None:
        if not isinstance(prof, list):
            raise ContractError("proficiency must be a list")
        for i, r in enumerate(prof):   # Timestream skips bad rows; anything this tool sends is already clean
            if isinstance(r, dict) and set(r) - set(PROF_KEYS):
                raise ContractError(f"proficiency[{i}] has keys other than {', '.join(PROF_KEYS)}")
    if doc.get("timeline") is not None:
        check_timeline(doc["timeline"])
    if len(dumps(doc).encode("utf-8")) > MAX_BYTES:
        raise ContractError("over 512 KB")


def _check_event_data(e: dict) -> None:
    """Stricter than Timestream (it keeps unknown data): known event types carry only their documented keys,
    so no player name or other ID can ride along. Unknown types stay allowed, as the contract says."""
    t, d = e["type"], e.get("data")
    if t not in EVENT_DATA_KEYS:
        return
    if d is None:
        return
    if not isinstance(d, dict):
        raise ContractError(f"{t} event data must be an object or null")
    extra = set(d) - set(EVENT_DATA_KEYS[t])
    if extra:
        raise ContractError(f"{t} event data has keys the contract doesn't list: {', '.join(sorted(extra))}")
    for k in ("victimHeroId", "killerHeroId"):
        if d.get(k) is not None and not is_hero_id(d[k]):
            raise ContractError(f"{t} event {k} must be a 4-digit hero ID or null")
    if t == "death" and d.get("cause") is not None and d["cause"] not in DEATH_CAUSES:
        raise ContractError("death event cause must be one of the death tags or null")
    if t == "ult" and d.get("state") not in ("ready", "used"):
        raise ContractError('ult event state must be "ready" or "used"')
    if t == "fight":
        if not _num(d.get("end")) or d["end"] < e["at"]:
            raise ContractError('fight event needs data.end (seconds) >= "at"')
        if d.get("result") not in FIGHT_RESULTS:
            raise ContractError('fight event result must be "win", "loss" or "even"')
        if d.get("open") not in (None, -1, 0, 1):
            raise ContractError("fight event open must be 1, 0 or -1")
    for k in ("us", "them", "team", "life"):
        if d.get(k) is not None and (not _num(d[k]) or d[k] < 0):
            raise ContractError(f"{t} event {k} must be a number >= 0")


def check_timeline(tl: Any) -> None:
    """Closed on purpose: only these keys, only numbers and hero IDs, so no name can be in it anywhere."""
    def bad(why: str) -> None:
        raise ContractError("timeline." + why)
    if not isinstance(tl, dict) or tl.get("v") != 1 or set(tl) - set(TIMELINE_KEYS):
        bad("v must be 1, with no other keys than " + ", ".join(TIMELINE_KEYS))
    lob = tl.get("lob") or []
    if len(lob) > 24:
        bad("lob has more than 24 rows")
    for r in lob:
        if set(r) - set(LOB_KEYS) or r.get("s") not in (0, 1) or r.get("me") not in (0, 1) or not all(is_hero_id(h) for h in r.get("h", [])):
            bad("lob rows need s, me, h (hero IDs) and known number keys")
        if "aw" in r and r["aw"] not in ("MVP", "SVP"):
            bad("lob aw is MVP or SVP")
        if any(not _int(r[k]) or r[k] < 0 for k in r if k not in ("h", "aw")):
            bad("lob numbers must be whole and >= 0")
    if sum(r["me"] for r in lob) > 1:
        bad("lob has more than one row of yours")
    if len(tl.get("kl") or []) > 1000 or len(tl.get("ft") or []) > 200 or len(tl.get("uc") or []) > 1500 or len(tl.get("rounds") or []) > 10:
        bad("too many kl, ft, uc or rounds")
    for k in tl.get("kl") or []:
        if len(k) != 6 or not _num(k[0]) or not 0 <= k[0] < 7200 or k[1] not in (1, -1) \
                or any(not _int(i) or not -1 <= i < max(1, len(lob)) for i in k[2:4]) or any(h != "" and not is_hero_id(h) for h in k[4:]):
            bad("kl rows are [seconds, 1 or -1, killer row, victim row, killer hero, victim hero]")
    for f in tl.get("ft") or []:
        if set(f) != {"s", "e", "w", "us", "th"} or not all(_num(v) for v in f.values()) or not 0 <= f["s"] <= f["e"] < 7200 or f["w"] not in (1, 0, -1):
            bad("ft rows are {s, e, w, us, th}")
    for c in tl.get("uc") or []:
        if len(c) != 2 or not _num(c[0]) or not 0 <= c[0] < 7200 or not _num(c[1]) or not 0 <= c[1] <= 100:
            bad("uc rows are [seconds, percent]")
    for name, keys in (("tm", {"us", "them", "kp", "dmg", "heal"}), ("seen", {"from", "to", "gap", "kills", "of"})):
        d = tl.get(name) or {}
        if set(d) - keys or any(v is not None and (not _num(v) or v < 0) for v in d.values()):
            bad(name + " holds only " + ", ".join(sorted(keys)))
    for r in tl.get("rounds") or []:
        if set(r) - {"at", "w"} or not _num(r.get("at")) or r["at"] < 0 or r.get("w") not in (None, 0, 1):
            bad("rounds rows are {at, w}")


def dumps(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=2)
