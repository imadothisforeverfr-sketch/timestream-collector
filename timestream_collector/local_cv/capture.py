"""Read-only screen capture of the game window.

Like Timestream, only window titles and rectangles are looked at (the way the taskbar does): the game's
process is never opened, and no game files, memory, logs or hooks are touched. The picture is taken with
mss (GDI screen copy) from the window's rectangle on whatever monitor it is on. Exclusive full screen
can come out black: use borderless or windowed.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass

# the left-edge strip that is gold after a win and blue after a loss, as fractions of the picture
STRIP_ROI = (0.013, (0.13, 0.20, 0.27))


@dataclass
class Frame:
    bgra: bytes
    width: int
    height: int

    def pixel(self, fx: float, fy: float) -> tuple[int, int, int]:
        x = min(self.width - 1, max(0, int(self.width * fx)))
        y = min(self.height - 1, max(0, int(self.height * fy)))
        i = (y * self.width + x) * 4
        b, g, r = self.bgra[i], self.bgra[i + 1], self.bgra[i + 2]
        return r, g, b

    def strip_rgb(self) -> tuple[int, int, int]:
        fx, ys = STRIP_ROI
        px = [self.pixel(fx, fy) for fy in ys]
        return tuple(sum(p[c] for p in px) // len(px) for c in range(3))  # type: ignore[return-value]


def _dpi_aware() -> None:
    # physical pixels everywhere, so window rectangles line up with the screen copy at 125% / 150% scaling
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def find_window(title_part: str = "Marvel Rivals") -> tuple[int, int, int, int] | None:
    """(left, top, width, height) of the game's client area, or None when no such window is visible."""
    if sys.platform != "win32":
        return None
    _dpi_aware()
    u = ctypes.windll.user32
    want = title_part.replace(" ", "").lower()
    found = []

    def title(h) -> str:
        n = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        return buf.value

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _l):
        if u.IsWindowVisible(h) and not u.IsIconic(h) and want in title(h).replace(" ", "").lower():
            found.append(h)
            return False
        return True

    fg = u.GetForegroundWindow()
    if fg and want in title(fg).replace(" ", "").lower():
        found.append(fg)
    else:
        u.EnumWindows(cb, 0)
    if not found:
        return None
    rc = wintypes.RECT()
    u.GetClientRect(found[0], ctypes.byref(rc))
    pt = wintypes.POINT(0, 0)
    u.ClientToScreen(found[0], ctypes.byref(pt))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    return (pt.x, pt.y, w, h) if w > 200 and h > 200 else None


def grab(rect: tuple[int, int, int, int]) -> Frame:
    import mss  # only needed for live capture
    left, top, width, height = rect
    with mss.MSS() if hasattr(mss, "MSS") else mss.mss() as s:
        img = s.grab({"left": left, "top": top, "width": width, "height": height})
    return Frame(bytes(img.bgra), img.width, img.height)


def load_image(path) -> Frame:
    """A saved screenshot (PNG / JPG / BMP) as a Frame, decoded by Windows itself (no extra packages)."""
    import asyncio
    from pathlib import Path

    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
    from winrt.windows.storage.streams import Buffer, DataWriter, InMemoryRandomAccessStream

    data = Path(path).read_bytes()

    async def go():
        stream = InMemoryRandomAccessStream()
        w = DataWriter(stream)
        w.write_bytes(data)
        await w.store_async()
        await w.flush_async()
        w.detach_stream()
        stream.seek(0)
        dec = await BitmapDecoder.create_async(stream)
        bmp = await dec.get_software_bitmap_async(BitmapPixelFormat.BGRA8, BitmapAlphaMode.PREMULTIPLIED)
        buf = Buffer(bmp.pixel_width * bmp.pixel_height * 4)
        bmp.copy_to_buffer(buf)
        return bytes(memoryview(buf)[: buf.length]), bmp.pixel_width, bmp.pixel_height

    bgra, width, height = asyncio.run(go())
    return Frame(bgra, width, height)
