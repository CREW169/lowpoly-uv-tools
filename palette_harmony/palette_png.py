# SPDX-License-Identifier: GPL-3.0-or-later
"""Palettes as small PNG pictures: one vertical stripe per color, in order.

The exact colors are also stored as text inside the file, so loading it back is lossless even
when two neighbours are the same color.
"""
import struct
import zlib

from . import harmony

SIZE = 64
KEYWORD = b"PaletteHarmony"
SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def stripes(count, size=SIZE):
    """The color index of every pixel in a row."""
    return [x * count // size for x in range(size)]


def encode(colors, size=SIZE):
    codes = [harmony.to_hex(c) for c in colors]
    row = b"\0" + b"".join(bytes.fromhex(codes[i]) for i in stripes(len(codes), size))
    return (SIGNATURE
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + _chunk(b"sRGB", b"\0")
            + _chunk(b"tEXt", KEYWORD + b"\0" + "-".join(codes).encode("ascii"))
            + _chunk(b"IDAT", zlib.compress(row * size, 9))
            + _chunk(b"IEND", b""))


def stored_colors(data):
    """The colors written by encode(), or None for any other picture."""
    if not data.startswith(SIGNATURE):
        return None
    pos = len(SIGNATURE)
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"tEXt" and body.startswith(KEYWORD + b"\0"):
            return harmony.parse_colors(body[len(KEYWORD) + 1:].decode("latin-1")) or None
        if kind in (b"IDAT", b"IEND"):
            return None
        pos += length + 12
    return None


def colors_of_row(pixels):
    """The stripes in one row of (r, g, b, a) pixels; blurred borders between them are skipped."""
    least = max(2, len(pixels) // 80)
    out, start = [], 0
    for x in range(1, len(pixels) + 1):
        if x == len(pixels) or max(abs(a - b) for a, b in zip(pixels[x], pixels[start])) > 0.012:
            color = tuple(pixels[start][:3])
            if x - start >= least and pixels[start][3] > 0.5:
                if not out or harmony.to_hex(out[-1]) != harmony.to_hex(color):
                    out.append(color)
            start = x
    return out
