"""Your own saved match files, read only: what a file is, and what it says about you.

What is known (2026-12-24): Marvel Rivals has not left a replay file on the PC this was made on, and no format is
published. So nothing here pretends to decode one. inspect() says what a file really is, from its first bytes; read()
gives numbers only for a format in DECODERS, which is empty until a real file has been seen and checked against the
scoreboard. Everything else is "Not captured locally", never a guess and never 0. An encrypted file stays shut: the tool
says so and stops. No player names, IDs or keys are kept or printed.
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import zlib
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable

NOT_CAPTURED = "Not captured locally"
AGGREGATES = ("healingReceivedBySource", "damageByAbility", "damageByEnemy")
UNREAL_MAGIC = 0x1CA2E27F                 # the engine's own local replay container
HEAD, MAX_EXPORT = 65536, 64 * 1024 * 1024
SUFFIXES = (".replay", ".demo", ".dem", ".rep", ".json", ".mp4", ".mkv")
KINDS = [(b"\x1f\x8b", "gzip"), (b"PK\x03\x04", "zip"), (b"\x28\xb5\x2f\xfd", "zstd"), (b"\x04\x22\x4d\x18", "lz4"), (b"7z\xbc\xaf\x27\x1c", "7z"),
         (b"SQLite format 3\0", "sqlite"), (b"\xc1\x83\x2a\x9e", "unreal-compressed")]
MIXED = 7.8                               # bits per byte from here on: compressed or encrypted, nothing readable
# header kind -> reader(path) giving {aggregate: value}; see the note at the top
DECODERS: dict[str, Callable[[Path], dict]] = {}


def default_folder() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Marvel" / "Saved" / "Demos"


def capture_folder() -> Path:
    """Where tools\\replay_capture.py puts its copies."""
    return Path(__file__).resolve().parents[1] / "state" / "replay_capture"


def allowed(p: Path, folder: Path | None = None) -> bool:
    """Only replay files and exports: never the game's logs, settings or packages."""
    p = Path(p).resolve()
    return p.suffix.lower() in SUFFIXES or any(f.resolve() in p.parents for f in (folder or default_folder(), capture_folder()))


def mixed(b: bytes) -> float:
    """Bits of surprise per byte: text about 4-5, plain game data up to 7, compressed or encrypted data close to 8."""
    n = len(b)
    return round(-sum(c / n * math.log2(c / n) for c in Counter(b).values()), 2) if n else 0.0


def unpacked(b: bytes) -> bytes | None:
    """The first bytes inside a gzip or zlib file (no key is needed for those), None when it is neither."""
    if not (b[:2] == b"\x1f\x8b" or len(b) > 2 and b[0] == 0x78 and (b[0] * 256 + b[1]) % 31 == 0):
        return None
    try:
        return zlib.decompressobj(47).decompress(b, 4096) or None
    except zlib.error:
        return None


def looks(b: bytes) -> str:
    """A name for the first bytes: a known signature, text, or what the mix of bytes says."""
    k = next((k for m, k in KINDS if b.startswith(m)), None)
    if k:
        return k
    if b[:4] == struct.pack("<I", UNREAL_MAGIC):
        return "unreal-replay"
    if b and sum(x in b"\t\r\n" or 32 <= x < 127 for x in b) >= 0.97 * len(b):
        return "text"
    return "unknown"


def unreal(b: bytes) -> dict | None:
    """The public part of an Unreal local replay header. The name inside is skipped and a key is not even looked at."""
    try:
        magic, ver = struct.unpack_from("<II", b, 0)
        if magic != UNREAL_MAGIC:
            return None
        out, i = {"version": ver}, 8
        if ver >= 7:                      # custom versions: a GUID and a number each
            n, = struct.unpack_from("<i", b, i)
            if not 0 <= n <= 1000:
                return out
            i += 4 + n * 20
        ms, _net, _cl, n = struct.unpack_from("<iIIi", b, i)
        i += 16 + (n if n >= 0 else -2 * n)
        struct.unpack_from("<I", b, i)    # is live
        i += 4 + (8 if ver >= 3 else 0)
        out["durationSec"] = round(ms / 1000, 1) if ms >= 0 else None
        if ver >= 2:
            out["compressed"] = bool(struct.unpack_from("<I", b, i)[0])
            i += 4
        if ver >= 6:
            out["encrypted"] = bool(struct.unpack_from("<I", b, i)[0])
        return out
    except struct.error:
        return {"version": None, "damaged": True}


def rivalsdata(j) -> dict | None:
    """What one of your RivalsData exports holds, as counts. No names, no player IDs."""
    if not isinstance(j, dict) or not isinstance(j.get("replay"), dict) or not isinstance(j.get("events"), list):
        return None
    r = j["replay"]
    n = Counter(str(e.get("type")) for e in j["events"] if isinstance(e, dict))
    size = lambda k: len(j[k]) if isinstance(j.get(k), (list, dict)) else 0   # noqa: E731
    return {"durationSec": r.get("duration_seconds"), "mode": r.get("mode"), "everySec": r.get("snapshot_interval_seconds"),
            "hasReplayCode": bool(r.get("code")), "players": size("players"), "kills": n["kill"], "ultimates": n["ultimate"],
            "heroSwaps": n["hero_swap"], "scoreboards": size("scoreboard"), "positions": size("positions"),
            "ultCharge": size("ultimates"), "objectives": size("objectives")}


def inspect(path: Path, folder: Path | None = None) -> dict:
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"no such file: {p}")
    if not allowed(p, folder):
        raise ValueError(f"{p.name}: only your own replay files and exports are read ({', '.join(SUFFIXES)})")
    st = p.stat()
    out = {"file": p.name, "bytes": st.st_size, "saved": datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
           "kind": "unknown", "encrypted": None, "note": "", "data": {k: None for k in AGGREGATES}, "status": NOT_CAPTURED}
    with p.open("rb") as f:
        b = f.read(HEAD)
    u = unreal(b) if len(b) >= 8 else None
    if not b:
        out.update(kind="empty", note="the file is empty")
    elif u:
        out.update(kind="unreal-replay", header=u, encrypted=u.get("encrypted"))
        out["note"] = ("damaged or cut short" if u.get("damaged") else "encrypted: left alone" if u.get("encrypted")
                       else "an Unreal replay container; the match data inside has no reader yet")
    elif b[4:8] == b"ftyp" or b[:4] == b"\x1a\x45\xdf\xa3":
        out.update(kind="video", note="a video, not a replay: it has pictures, no match data")
    elif b.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] == b"{":
        try:
            d = rivalsdata(json.loads(p.read_bytes().decode("utf-8-sig"))) if st.st_size <= MAX_EXPORT else None
            out.update(kind="rivalsdata-export" if d else "json", **({"contents": d} if d else {}))
            out["note"] = ("import it in Timestream; it has no abilities, damage per enemy, healing per teammate or bans"
                           if d else "JSON of an unknown shape")
        except ValueError:
            out.update(kind="json", note="damaged or cut short")
    else:
        seen, inside = looks(b), unpacked(b)
        out["kind"] = "unknown" if seen == "text" else seen
        out["bitsPerByte"] = mixed(b)
        out["note"] = "no reader for this kind of file"
        if inside is not None:
            out.update(kind="gzip" if b[:2] == b"\x1f\x8b" else "zlib", encrypted=False, inside=looks(inside))
            out["note"] = f"compressed, not encrypted; inside: {out['inside']}. No reader for it yet"
        elif seen == "text":
            out["note"] = "readable text, no reader for it"
        elif seen == "unknown" and len(b) >= 4096:
            out["note"] = ("compressed in an unnamed way or encrypted, which can't be told from outside: left alone" if out["bitsPerByte"] >= MIXED
                           else "not encrypted as a whole: plain data of an unknown format")
    return out


def clean(raw: dict | None) -> dict:
    """A decoder's answer, checked: whole numbers >= 0 by hero ID or ability name; anything else makes that part None."""
    out: dict = {}
    for k in AGGREGATES:
        v = (raw or {}).get(k)
        key = (lambda x: isinstance(x, str) and 1 <= len(x) <= 60) if k == "damageByAbility" else (lambda x: isinstance(x, str) and re.fullmatch(r"\d{4}", x))
        ok = isinstance(v, dict) and v and all(key(a) and type(n) is int and n >= 0 for a, n in v.items())
        out[k] = dict(v) if ok else None
    return out


def read(path: Path, folder: Path | None = None) -> dict:
    """inspect() plus the numbers, when there is a proven reader for this kind of file."""
    out = inspect(path, folder)
    dec = DECODERS.get(out["kind"])
    if dec and not out["encrypted"] and not (out.get("header") or {}).get("damaged"):
        try:
            out["data"] = clean(dec(Path(path)))
        except Exception as ex:              # noqa: BLE001  a file of another version: say so, give nothing
            out["note"] = f"couldn't be read ({type(ex).__name__})"
    if any(v is not None for v in out["data"].values()):
        out["status"] = "ok"
    return out


def captured(doc: dict, folder: Path | None = None) -> Path | None:
    """The copy tools\\replay_capture.py made of this match's replay: only with the same replay ID, and only if it is the one."""
    code, hit = (doc.get("match") or {}).get("replayId"), []
    for j in sorted((Path(folder) if folder else capture_folder()).glob("*/capture.json")) if code else ():
        try:
            r = json.loads(j.read_text(encoding="utf-8"))
            if r.get("v") == 1 and str(r.get("replayId")) == str(code):
                hit = [p for f in r["files"] if f.get("copy") and (p := j.parent / Path(f["copy"]).name).is_file()] or hit      # the latest look counts
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return hit[0] if len(hit) == 1 else None


def find(doc: dict, folder: Path | None = None, window: float = 900.0) -> Path | None:
    """The file of this match: its replay code in the name, else the only one saved in the `window` seconds after the end."""
    d = Path(folder) if folder else default_folder()
    m = doc.get("match") or {}
    try:
        files = [(p, p.stat().st_mtime) for p in d.iterdir() if p.is_file()]
        end = datetime.fromisoformat(m["endedAt"]).timestamp()
    except (OSError, KeyError, TypeError, ValueError):
        return None
    code = m.get("replayId")
    hit = [p for p, _t in files if code and re.search(rf"(?<!\d){re.escape(str(code))}(?!\d)", p.name)]
    hit = hit or [p for p, t in files if -60 <= t - end <= window]
    return hit[0] if len(hit) == 1 else None
