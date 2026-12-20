"""The archived_ mark: a 1px frame with a block cursor, drawn on a 16x16 pixel grid.

One grid feeds every copy, so the tab icon and the desktop icon never drift apart:
  - svg()  -> the tab icon, inlined in web/index.html as a data: URI
  - ico()  -> web/archived.ico (16-256px), for /favicon.ico and the Windows shortcut

Regenerate the committed files after changing GRID:  python -m archived.icon
Stdlib only; every size is a whole-number scale of the grid, so edges stay hard.
"""

from __future__ import annotations

import struct
import sys
import urllib.parse
import zlib
from pathlib import Path

BG = (0x11, 0x11, 0x11)
FG = (0xE6, 0xE6, 0xE6)

# '#' = fg, '.' = bg. The frame sits 1px in from the edge; the cursor rests low-left, like a prompt.
GRID = (
    "................",
    ".##############.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".#..#####.....#.",
    ".#..#####.....#.",
    ".#............#.",
    ".#............#.",
    ".##############.",
    "................",
)
ICO_SIZES = (16, 32, 48, 64, 128, 256)

WEB_DIR = Path(__file__).resolve().parent / "web"
ICO_PATH = WEB_DIR / "archived.ico"
INDEX_PATH = WEB_DIR / "index.html"


def _rects() -> list[tuple[int, int, int, int]]:
    """(x, y, width, height): each horizontal run of fg pixels, stacked with the same run in the rows below."""
    open_rects: dict[tuple[int, int], list[int]] = {}
    done: list[list[int]] = []
    for y, row in enumerate(GRID):
        runs, x = [], 0
        while x < len(row):
            if row[x] == "#":
                start = x
                while x < len(row) and row[x] == "#":
                    x += 1
                runs.append((start, x - start))
            else:
                x += 1
        still = {}
        for key in runs:
            rect = open_rects.pop(key, None)
            if rect is not None and rect[1] + rect[3] == y:
                rect[3] += 1
            else:
                rect = [key[0], y, key[1], 1]
            still[key] = rect
        done.extend(open_rects.values())
        open_rects = still
    done.extend(open_rects.values())
    return sorted((x, y, w, h) for x, y, w, h in done)


def svg() -> str:
    hexc = lambda c: "#%02x%02x%02x" % c  # noqa: E731
    path = "".join(f"M{x} {y}h{w}v{h}h-{w}z" for x, y, w, h in _rects())
    return (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' shape-rendering='crispEdges'>"
        f"<rect width='16' height='16' fill='{hexc(BG)}'/>"
        f"<path fill='{hexc(FG)}' d='{path}'/></svg>"
    )


def svg_data_uri() -> str:
    return "data:image/svg+xml," + urllib.parse.quote(svg(), safe=" '=/:,.-")


def _png(size: int) -> bytes:
    scale = size // len(GRID)
    raw = bytearray()
    for row in GRID:
        line = b"\x00" + b"".join(bytes(FG if ch == "#" else BG) * scale for ch in row)
        raw += line * scale

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def ico() -> bytes:
    """A Windows .ico with one PNG image per size (Vista+ reads PNG entries at every size)."""
    images = [_png(s) for s in ICO_SIZES]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in zip(ICO_SIZES, images):
        dim = 0 if size >= 256 else size  # 0 means 256 in an icon directory
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 24, len(data), offset)
        offset += len(data)
    return out + b"".join(images)


def icon_link() -> str:
    return f'<link rel="icon" href="{svg_data_uri()}">'


def main() -> int:
    ICO_PATH.write_bytes(ico())
    html = INDEX_PATH.read_text(encoding="utf-8")
    start = html.index('<link rel="icon"')
    end = html.index(">", start) + 1
    INDEX_PATH.write_text(html[:start] + icon_link() + html[end:], encoding="utf-8")
    print(f"wrote {ICO_PATH.name} ({', '.join(map(str, ICO_SIZES))}px) and the tab icon in {INDEX_PATH.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
