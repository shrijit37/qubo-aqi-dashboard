"""Generate the app's PNG assets using only the Python standard library."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "assets"
ROOT.mkdir(parents=True, exist_ok=True)


def write_png(path: Path, width: int, height: int, pixels: bytes) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + pixels[y * width * 4 : (y + 1) * width * 4] for y in range(height))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def app_icon(size: int, transparent: bool = False) -> bytes:
    out = bytearray(size * size * 4)
    cx = cy = size / 2
    radius = size * 0.34
    for y in range(size):
        for x in range(size):
            i = (y * size + x) * 4
            dx, dy = x - cx, y - cy
            dist = math.hypot(dx, dy)
            if transparent:
                # White silhouette of the AQI orb for Android's small icon.
                alpha = 255 if dist <= radius else 0
                out[i : i + 4] = bytes((255, 255, 255, alpha))
                continue
            if dist <= radius * 1.22:
                # Soft green/cyan orb on a dark night-sky tile.
                t = max(0.0, min(1.0, (dist - radius * 0.2) / (radius * 1.02)))
                r = int(12 + 24 * (1 - t))
                g = int(225 - 90 * t)
                b = int(80 + 110 * t)
                a = 255 if dist <= radius else int(255 * max(0.0, 1 - (dist - radius) / (radius * 0.22)))
                out[i : i + 4] = bytes((r, g, b, a))
            elif dist <= radius * 1.35:
                out[i : i + 4] = bytes((130, 180, 160, 120))
            else:
                out[i : i + 4] = bytes((8, 17, 31, 255))
    return bytes(out)


write_png(ROOT / "icon.png", 512, 512, app_icon(512))
write_png(ROOT / "adaptive-icon.png", 512, 512, app_icon(512))
write_png(ROOT / "splash.png", 512, 512, app_icon(512))
write_png(ROOT / "notification-icon.png", 96, 96, app_icon(96, transparent=True))
print("Generated assets in", ROOT)
