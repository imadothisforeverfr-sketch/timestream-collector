"""One clearly-fake match that uses every part of the contract: required fields, own-source-only
fields left null, a lobby without UIDs, one event of each documented type (2.0.2: kill / death with
hero IDs, a fight window, minimap positions) and a proficiency row. The name has "sample" in it,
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
            contract.fight_event(55, 75, "win"),
            contract.kill_event(61, "1011", pos={"x": 0.42, "y": 0.58, "space": "minimap"}),
            {"at": 95, "type": "assist", "data": None},
            contract.death_event(140, "1029", "caught alone", pos={"x": 0.61, "y": 0.33, "space": "minimap"}),
            {"at": 190, "type": "ult", "data": {"state": "ready"}},
            {"at": 200, "type": "ult", "data": {"state": "used"}},
            contract.kill_event(204, None),
            {"at": 240, "type": "round", "data": {"n": 1, "result": "win"}},
            {"at": 300, "type": "objective", "data": {"text": "point captured"}},
            {"at": 305, "type": "note", "data": {"text": f"collector sample run {run}"}},
        ],
        proficiency=[{"heroId": "1036", "level": 12, "points": 340, "pointsToNext": 60}],
    )
    return doc
