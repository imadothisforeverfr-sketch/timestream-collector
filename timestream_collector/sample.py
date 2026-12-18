"""One clearly-fake match that uses every part of the contract: required fields, server-only
fields left null, a lobby without UIDs, and one event of each documented type."""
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
            {"at": 61, "type": "kill", "data": {"victimHeroId": None, "byMe": True}},
            {"at": 95, "type": "assist", "data": None},
            {"at": 140, "type": "death", "data": {"killerHeroId": None, "cause": "caught alone"}},
            {"at": 200, "type": "ult", "data": {"state": "used"}},
            {"at": 240, "type": "round", "data": {"n": 1, "result": "win"}},
            {"at": 300, "type": "objective", "data": {"text": "point captured"}},
            {"at": 305, "type": "note", "data": {"text": f"collector sample run {run}"}},
        ],
    )
    return doc
