"""Lossless PNG in and out with the standard library only (zlib), so calibration and its tests need no extra packages.

Reads 8-bit greyscale, RGB, RGBA, grey+alpha and palette PNGs, non-interlaced (what Snipping Tool, the Print Screen
key and this module write). Anything else falls back to Windows' own decoder (capture.load_image).
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

from .capture import Frame

SIG = b"\x89PNG\r\n\x1a\n"


class PngError(ValueError):
    pass


def _chunks(data: bytes):
    i = 8
    while i < len(data):
        n = struct.unpack(">I", data[i:i + 4])[0]
        yield data[i + 4:i + 8], data[i + 8:i + 8 + n]
        i += 12 + n


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def decode(data: bytes, alpha: bool = False) -> Frame:
    if not data.startswith(SIG):
        raise PngError("not a PNG file")
    idat, plte = [], b""
    w = h = depth = ctype = interlace = None
    for kind, body in _chunks(data):
        if kind == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            plte = body
        elif kind == b"IDAT":
            idat.append(body)
    if w is None or depth != 8 or interlace or ctype not in (0, 2, 3, 4, 6):
        raise PngError("only 8-bit, non-interlaced PNGs are read here")
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    out = bytearray(w * h * 4)
    prev = bytearray(stride)
    pos = 0
    for y in range(h):
        f = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                line[i] = (line[i] + ((line[i - bpp] if i >= bpp else 0) + prev[i]) // 2) & 255
        elif f == 4:
            for i in range(stride):
                line[i] = (line[i] + _paeth(line[i - bpp] if i >= bpp else 0, prev[i], prev[i - bpp] if i >= bpp else 0)) & 255
        elif f != 0:
            raise PngError(f"bad PNG filter {f}")
        o = y * w * 4
        row = memoryview(out)[o:o + w * 4]
        if ctype in (2, 6):
            row[0::4], row[1::4], row[2::4] = line[2::bpp], line[1::bpp], line[0::bpp]
        elif ctype == 3:
            rgb = b"".join(plte[i * 3:i * 3 + 3] for i in line)
            row[0::4], row[1::4], row[2::4] = rgb[2::3], rgb[1::3], rgb[0::3]
        else:
            row[0::4] = row[1::4] = row[2::4] = line[0::bpp]
        row[3::4] = line[3::4] if ctype == 6 and alpha else b"\xff" * w
        prev = line
    return Frame(bytes(out), w, h)


def read(path) -> Frame:
    data = Path(path).read_bytes()
    try:
        return decode(data)
    except PngError:
        from .capture import load_image   # 16-bit / interlaced / JPG: Windows' own decoder
        return load_image(path)


def encode(frame: Frame, box: tuple[int, int, int, int] | None = None) -> bytes:
    x0, y0, x1, y1 = box or (0, 0, frame.width, frame.height)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(frame.width, x1), min(frame.height, y1)
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    rows = bytearray()
    for y in range(y0, y0 + h):
        rows.append(0)
        a = (y * frame.width + x0) * 4
        seg = frame.bgra[a:a + w * 4]
        rgb = bytearray(w * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = seg[2::4], seg[1::4], seg[0::4]
        rows += rgb
    def chunk(k, b):
        return struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b) & 0xFFFFFFFF)
    return SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b"")


def write(path, frame: Frame, box=None) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(encode(frame, box))
    tmp.replace(p)
    return p
