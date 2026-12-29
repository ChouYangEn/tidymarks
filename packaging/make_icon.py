"""Draw packaging/bookmark-tagger.ico (the app logo: white bookmark on an indigo-violet rounded square).

    python packaging/make_icon.py

Standard library only (zlib + struct): every size is rendered with 4x4 supersampling and stored as a
PNG inside the .ico (Windows Vista+). The result is committed; rerun only when the logo changes.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
TOP, BOTTOM = (0x4F, 0x46, 0xE5), (0x7C, 0x3A, 0xED)  # same gradient as the web page logo
# bookmark outline in a 24x24 box (the page's "i-book" symbol: M6 3h12v18l-6-4-6 4z)
BOOKMARK = [(6, 3), (18, 3), (18, 21), (12, 17), (6, 21)]


def _inside_polygon(x: float, y: float, poly) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _inside_rounded(x: float, y: float, n: float, r: float) -> bool:
    cx = min(max(x, r), n - r)
    cy = min(max(y, r), n - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def render(n: int) -> bytes:
    ss = 4
    radius = n * 0.22
    # bookmark scaled into the middle 70% of the square
    scale, off = n * 0.70 / 24, n * 0.15
    poly = [(px * scale + off, py * scale + off) for px, py in BOOKMARK]
    rows = []
    for y in range(n):
        row = bytearray([0])  # PNG filter type 0
        t = y / max(1, n - 1)
        bg = tuple(round(TOP[k] + (BOTTOM[k] - TOP[k]) * t) for k in range(3))
        for x in range(n):
            cover = white = 0
            for sy in range(ss):
                for sx in range(ss):
                    fx, fy = x + (sx + 0.5) / ss, y + (sy + 0.5) / ss
                    if _inside_rounded(fx, fy, n, radius):
                        cover += 1
                        if _inside_polygon(fx, fy, poly):
                            white += 1
            total = ss * ss
            if cover == 0:
                row += bytes(4)
                continue
            w = white / cover
            rgb = [round(bg[k] * (1 - w) + 255 * w) for k in range(3)]
            row += bytes(rgb + [round(255 * cover / total)])
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def build_ico(path: Path) -> None:
    images = [render(n) for n in SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for n, png in zip(SIZES, images):
        dim = 0 if n >= 256 else n
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    path.write_bytes(header + entries + data)


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "bookmark-tagger.ico"
    build_ico(out)
    print(f"wrote {out} ({out.stat().st_size} bytes)")
