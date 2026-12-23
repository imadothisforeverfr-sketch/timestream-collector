"""Running by itself: Timestream starts `collector.py --watch --with-game` when Marvel Rivals opens, and the collector
ends on its own once the game is closed. Only the NAMES in Windows' list of running programs are looked at (what Task
Manager shows); the game itself is never opened, read or touched."""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

GAME = "marvel-win64-shipping.exe"
CHECK_SEC = 5.0        # how often the list is looked at
GONE_SEC = 20.0        # the game must be gone this long (it restarts itself after some updates)
START_SEC = 180.0      # started before the game: how long to wait for it
ALREADY = 3            # exit code: another collector is already watching
_locks: list = []


def program_names() -> list[str]:
    """Names of the running programs, lower case."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("pri", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("name", wintypes.WCHAR * 260)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)
    if snap in (None, ctypes.c_void_p(-1).value):
        raise OSError("the list of running programs can't be read")
    out, e = [], Entry()
    e.size = ctypes.sizeof(Entry)
    try:
        more = k.Process32FirstW(snap, ctypes.byref(e))
        while more:
            out.append(e.name.lower())
            more = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


class GameGone:
    """Call it after each poll: True once the game was there and has been closed for a while, or never came."""

    def __init__(self, names=program_names, clock=time.monotonic):
        self.names, self.clock = names, clock
        self.start = self.checked = clock()
        self.checked -= CHECK_SEC
        self.last_seen: float | None = None

    def __call__(self) -> bool:
        now = self.clock()
        if now - self.checked >= CHECK_SEC:
            self.checked = now
            try:
                up = GAME in self.names()
            except OSError:
                up = True                    # can't tell: keep going
            if up:
                self.last_seen = now
        if self.last_seen is None:
            return now - self.start >= START_SEC
        return now - self.last_seen >= GONE_SEC


def only_one(name: str = "TimestreamCollectorWatch") -> bool:
    """False when another collector is already watching the screen (two would send every match twice)."""
    if sys.platform != "win32":
        return True
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    h = k.CreateMutexW(None, 0, name)
    if h and ctypes.get_last_error() == 183:       # it exists already
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle(h)
        return False
    _locks.append(h)                               # held until this program ends
    return True


class Stamped:
    """A log file whose lines start with the time."""

    def __init__(self, f):
        self.f, self.new = f, True

    def write(self, s: str) -> int:
        for part in s.splitlines(keepends=True):
            self.f.write(time.strftime("%H:%M:%S ") + part if self.new else part)
            self.new = part.endswith("\n")
        return len(s)

    def flush(self) -> None:
        self.f.flush()


def log_to(path: Path, keep: int = 5) -> None:
    """No window to print in: what it says goes to one small file. The last few stay as auto.1.log (the newest) and up."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        for i in range(keep, 0, -1):
            old = path if i == 1 else path.with_name(f"{path.stem}.{i - 1}{path.suffix}")
            if old.exists():
                old.replace(path.with_name(f"{path.stem}.{i}{path.suffix}"))
    except OSError:
        pass                                   # still open in another collector: just start over
    f = Stamped(open(path, "w", encoding="utf-8", buffering=1))
    sys.stdout = sys.stderr = f
