from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[1] / "public" / "icons"


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + chunk_type + data + struct.pack("!I", crc)


def _render_icon(size: int) -> bytes:
    # Anthropic editorial monochrome: Ink (#141413) ground + Warm Ivory (#faf9f5) geometric mark + hairline ring (#3d3d3a)
    bg = (20, 20, 19)
    fg = (250, 249, 245)
    ring = (61, 61, 58)
    cx = cy = size / 2.0
    r_outer = size * 0.36
    r_inner = size * 0.345

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        dy = y - cy
        ny = (y - size * 0.24) / (size * 0.52)
        for x in range(size):
            dx = x - cx
            dist = math.hypot(dx, dy)
            px = bg
            if r_inner <= dist <= r_outer:
                px = ring
            # Minimal geometric editorial "M" / twin-slash mark
            if 0.0 <= ny <= 1.0:
                nx = (x - cx) / (size * 0.28)
                # Left leg & right leg
                if abs(nx + 0.85) < 0.14 or abs(nx - 0.85) < 0.14:
                    px = fg
                # Inner V diagonals
                if ny <= 0.62 and (abs(nx + 0.85 - ny * 1.37) < 0.13 or abs(nx - 0.85 + ny * 1.37) < 0.13):
                    px = fg
            rows.extend((px[0], px[1], px[2], 255))

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        (OUT_DIR / name).write_bytes(_render_icon(size))
    print(f"Generated monochrome Anthropic-editorial icons in {OUT_DIR}")


if __name__ == "__main__":
    main()
