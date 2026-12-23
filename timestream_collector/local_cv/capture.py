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


LAST_SCALE: int | None = None   # display scale (%) of the window find_window last found


def window_scale() -> int | None:
    return LAST_SCALE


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
    global LAST_SCALE
    try:   # the window's own DPI (Windows 10 1607+): 96 = 100 %, 144 = 150 % ...
        LAST_SCALE = int(round(u.GetDpiForWindow(found[0]) * 100 / 96)) or None
    except (AttributeError, OSError):
        LAST_SCALE = None
    rc = wintypes.RECT()
    u.GetClientRect(found[0], ctypes.byref(rc))
    pt = wintypes.POINT(0, 0)
    u.ClientToScreen(found[0], ctypes.byref(pt))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    return (pt.x, pt.y, w, h) if w > 200 and h > 200 else None


_GRABBER = None   # one screen grabber for the whole run: making one per frame cost 15-75 ms


def grab(rect: tuple[int, int, int, int]) -> Frame:
    global _GRABBER
    import mss  # only needed for live capture
    left, top, width, height = rect
    if _GRABBER is None:
        _GRABBER = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
    try:
        img = _GRABBER.grab({"left": left, "top": top, "width": width, "height": height})
    except Exception:
        _GRABBER = None   # a lost device context (display change): a fresh grabber next time
        raise
    return Frame(bytes(img.bgra), img.width, img.height)


def is_wide(width: int, height: int) -> bool:
    """Wider than 16:9 by more than a little: 21:9 and 32:9 screens."""
    return width / max(1, height) > 1.85


# what the game may keep at the edges of an ultrawide window, in units of a 1080 high picture: (width, height) from each corner.
# Between them is the middle of the screen, where the scoreboard, Tab and the loading screen are drawn.
CORNERS = {"top left": (560, 160), "top right": (640, 230), "bottom left": (560, 235), "bottom right": (520, 235)}


def widescreen(frame: Frame, edge: bool) -> Frame:
    """An ultrawide picture as the 16:9 one every place was measured on: its middle, and (edge) the corners of the real window
    in the corners. .raw keeps the whole picture."""
    import numpy as np
    H, W = frame.height, frame.width
    w = int(round(H * 16 / 9))
    a = np.frombuffer(frame.bgra, np.uint8).reshape(H, W, 4)
    x0 = (W - w) // 2
    b = a[:, x0:x0 + w]
    if edge:
        b = b.copy()
        for k, (cw, ch) in CORNERS.items():
            cw, ch = int(cw * H / 1080), int(ch * H / 1080)
            y = slice(0, ch) if k.startswith("top") else slice(H - ch, H)
            if k.endswith("left"):
                b[y, :cw] = a[y, :cw]
            else:
                b[y, w - cw:] = a[y, W - cw:]
    out = Frame(b.tobytes(), w, H)
    out.raw = frame                             # type: ignore[attr-defined]
    return out


def crop(frame: Frame, box: tuple[int, int, int, int], k: int = 1) -> Frame:
    """A region of a frame, optionally enlarged k times (k = 1 or 2; small text OCRs better at 2x). C-speed slicing."""
    from array import array
    x0, y0, x1, y1 = (max(0, box[0]), max(0, box[1]), min(frame.width, box[2]), min(frame.height, box[3]))
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    row = frame.width * 4
    rows = [frame.bgra[(y0 + j) * row + x0 * 4:(y0 + j) * row + x1 * 4] for j in range(h)]
    if k == 1:
        return Frame(b"".join(rows), w, h)
    out = []
    for r in rows:
        a = array("I", r)
        b = array("I", bytes(len(a) * 8))
        b[0::2] = a
        b[1::2] = a
        bb = b.tobytes()
        out.append(bb)
        out.append(bb)
    return Frame(b"".join(out), w * 2, h * 2)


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


def _decode(data: bytes) -> Frame:
    import asyncio

    async def go():
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
        from winrt.windows.storage.streams import Buffer, DataWriter, InMemoryRandomAccessStream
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


def clip_frames(path, times: list[float]) -> list[Frame]:
    """Frames of a video clip (mp4) at the given seconds, decoded by Windows itself, held in memory only:
    the calibration check reads your own recordings without saving any picture of them. Video is lossy, so the
    check's thresholds must tolerate compression. Needs winrt-Windows.Media.Editing (requirements-cv.txt)."""
    import asyncio
    from datetime import timedelta
    from pathlib import Path

    try:
        from winrt.windows.media.editing import MediaClip, MediaComposition, VideoFramePrecision
        from winrt.windows.storage import StorageFile
        from winrt.windows.storage.streams import Buffer, InputStreamOptions
    except ImportError as ex:
        raise RuntimeError("reading clips needs winrt-Windows.Media.Editing and winrt-Windows.Storage: "
                           "pip install -r requirements-cv.txt") from ex

    async def go():
        f = await StorageFile.get_file_from_path_async(str(Path(path).resolve()))
        clip = await MediaClip.create_from_file_async(f)
        p = clip.get_video_encoding_properties()
        comp = MediaComposition()
        comp.clips.append(clip)
        dur = clip.original_duration.total_seconds() if hasattr(clip.original_duration, "total_seconds") else None
        out = []
        for t in times:
            if dur is not None and t > dur:
                raise RuntimeError(f"{Path(path).name} is {dur:.1f} s long; no frame at {t} s")
            s = await comp.get_thumbnail_async(timedelta(seconds=t), p.width, p.height, VideoFramePrecision.NEAREST_FRAME)
            buf = Buffer(int(s.size))
            buf = await s.read_async(buf, int(s.size), InputStreamOptions.NONE)
            out.append(bytes(memoryview(buf)[: buf.length]))
        return out

    return [_decode(b) for b in asyncio.run(go())]
