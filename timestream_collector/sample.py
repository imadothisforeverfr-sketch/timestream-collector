"""One clearly-fake match that uses every part of the contract: required fields, own-source-only
fields left null, a lobby without UIDs, one event of each documented type (2.0.2: kill / death with
hero IDs, a fight window, minimap positions), a proficiency row and a short timeline. The name has "sample" in it,
so Timestream never saves it as a game or a proficiency reading."""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta

from . import __version__, contract


def make() -> dict:
    run = uuid.uuid4().hex[:12]
    ended = datetime.now().astimezone().replace(microsecond=0) - timedelta(minutes=5, seconds=random.randint(0, 59))
    doc = contract.build(
        source_name="timestream-collector-sample",
        source_version=__version__,
        source_kind="other",
        ended_at=ended,
        mode="Quick Play",
        result="win",
        hero_ids=["1036"],
        # matchId stays null on purpose: a made-up ID could later join a real saved game.
        # Each sample still gets its own endedAt second and a unique file name, and the note says which run it was.
        match={"durationSec": 612, "map": None, "score": "2-1"},
        me={"role": "Duelist", "kills": 12, "deaths": 3, "assists": 4, "finalHits": 7,
            "damageDealt": 14250, "damageTaken": 8100, "damageBlocked": 0, "healingGiven": 0,
            "accuracy": 41.5, "rankPointsDelta": None},
        lobby=[
            {"team": 0, "isMe": True, "name": None, "heroIds": ["1036"], "kills": 12, "deaths": 3,
             "assists": 4, "damageDealt": 14250, "healingGiven": 0, "damageBlocked": 0},
            {"team": 1, "isMe": False, "name": None, "heroIds": ["1011"], "kills": None, "deaths": None,
             "assists": None, "damageDealt": None, "healingGiven": None, "damageBlocked": None},
        ],
        events=[
            contract.fight_event(55, 75, "win", us=3, them=1, opened=1),
            contract.kill_event(61, "1011", pos={"x": 0.42, "y": 0.58, "space": "minimap"}),
            {"at": 95, "type": "assist", "data": None},
            contract.death_event(140, "1029", "caught alone", pos={"x": 0.61, "y": 0.33, "space": "minimap"}, us=4, them=6, life=140),
            {"at": 190, "type": "ult", "data": {"state": "ready"}},
            contract.ult_event(200, "used", team=1, us=6, them=6),
            contract.kill_event(204, None),
            {"at": 240, "type": "round", "data": {"n": 1, "result": "win"}},
            {"at": 300, "type": "objective", "data": {"text": "point captured"}},
            {"at": 305, "type": "note", "data": {"text": f"collector sample run {run}"}},
        ],
        proficiency=[{"heroId": "1036", "level": 12, "points": 340, "pointsToNext": 60}],
        timeline={
            "v": 1,
            "lob": [{"s": 1, "me": 1, "h": ["1036"], "k": 12, "d": 3, "a": 4, "fh": 7, "dmg": 14250, "heal": 0, "blk": 0, "fk": 1, "fd": 0, "kw": 1},
                    {"s": 0, "me": 0, "h": ["1011"], "k": 9, "d": 6, "a": 2, "fk": 0, "fd": 1, "kw": 0}],
            "kl": [[61, 1, 0, 1, "1036", "1011"], [140, -1, -1, 0, "1029", "1036"], [204, 1, 0, -1, "1036", ""]],
            "ft": [{"s": 55, "e": 75, "w": 1, "us": 3, "th": 1}],
            "uc": [[100, 45], [150, 80], [190, 100], [200, 0]],
            "tm": {"us": 24, "them": 17, "kp": 67, "dmg": 22, "heal": 0},
            "rounds": [{"at": 0}, {"at": 240}],
            "seen": {"from": 0, "to": 612, "gap": 0, "kills": 3, "of": 41}},
    )
    return doc
