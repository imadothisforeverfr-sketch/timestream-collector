"""Windows' built-in text recognition (Windows.Media.Ocr), the same engine Timestream's READ MY SCREEN uses.
Needs the winrt packages from requirements-cv.txt. Imported only when local_cv actually runs."""
from __future__ import annotations

import asyncio

from .parse import Word


class OcrUnavailable(RuntimeError):
    pass


class WinOcr:
    def __init__(self):
        try:
            from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.storage.streams import DataWriter
        except ImportError as ex:
            raise OcrUnavailable("Windows OCR packages aren't installed: pip install -r requirements-cv.txt") from ex
        self._sb, self._fmt, self._alpha, self._dw = SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode, DataWriter
        self.engine = OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise OcrUnavailable("No Windows text-recognition language is installed "
                                 "(Settings > Time & language > Language & region > add one with text recognition).")
        self.max_dim = int(OcrEngine.max_image_dimension)

    def read(self, bgra: bytes, width: int, height: int) -> list[Word]:
        """Words with boxes in the given picture's pixels. Pictures over the engine's limit are halved first."""
        scale = 1
        while max(width, height) // scale > self.max_dim:
            scale *= 2
        if scale > 1:
            bgra, width, height = _shrink(bgra, width, height, scale)
        w = self._dw()
        w.write_bytes(bgra)
        bmp = self._sb.create_copy_from_buffer(w.detach_buffer(), self._fmt.BGRA8, width, height, self._alpha.PREMULTIPLIED)
        res = asyncio.run(_recognize(self.engine, bmp))
        out = []
        for line in res.lines:
            for word in line.words:
                b = word.bounding_rect
                out.append(Word(word.text, b.x * scale, b.y * scale, b.width * scale, b.height * scale))
        return out


async def _recognize(engine, bmp):
    return await engine.recognize_async(bmp)


def _shrink(bgra: bytes, width: int, height: int, k: int) -> tuple[bytes, int, int]:
    nw, nh = width // k, height // k
    row = width * 4
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        src = (y * k) * row
        line = bgra[src:src + row]
        dst = y * nw * 4
        for x in range(nw):
            s = x * k * 4
            out[dst + x * 4: dst + x * 4 + 4] = line[s:s + 4]
    return bytes(out), nw, nh
