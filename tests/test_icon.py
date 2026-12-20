"""The archived_ mark: one 16x16 grid behind the tab icon and the desktop .ico."""

import struct
import zlib

from archived import icon


def test_grid_is_16_square_and_two_colour():
    assert len(icon.GRID) == 16 and all(len(row) == 16 for row in icon.GRID)
    assert set("".join(icon.GRID)) == {"#", "."}


def test_committed_files_match_the_grid():
    # run `python -m archived.icon` after changing GRID
    assert icon.ICO_PATH.read_bytes() == icon.ico()
    assert icon.icon_link() in icon.INDEX_PATH.read_text(encoding="utf-8")


def test_svg_paints_exactly_the_grid():
    painted = set()
    for x, y, w, h in icon._rects():
        cells = {(x + i, y + j) for i in range(w) for j in range(h)}
        assert not cells & painted  # no overlaps
        painted |= cells
    want = {(x, y) for y, row in enumerate(icon.GRID) for x, ch in enumerate(row) if ch == "#"}
    assert painted == want


def test_tab_icon_is_a_data_uri_the_csp_allows():
    uri = icon.svg_data_uri()
    assert uri.startswith("data:image/svg+xml,")  # img-src 'self' data:
    assert "#" not in uri and "<" not in uri and '"' not in uri


def _png_pixels(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, size = 8, b"", None
    while pos < len(data):
        (length,), kind = struct.unpack(">I", data[pos:pos + 4]), data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        assert struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0] == zlib.crc32(kind + body)
        if kind == b"IHDR":
            w, h, depth, ctype = struct.unpack(">IIBB", body[:10])
            assert (w, depth, ctype) == (h, 8, 2)
            size = w
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = 1 + 3 * size
    rows = [raw[i * stride:(i + 1) * stride] for i in range(size)]
    assert all(r[0] == 0 for r in rows)
    return size, [[tuple(r[1 + 3 * x:4 + 3 * x]) for x in range(size)] for r in rows]


def test_ico_holds_every_size_as_a_hard_edged_scale_of_the_grid():
    data = icon.ico()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, count) == (0, 1, len(icon.ICO_SIZES))
    for n, want in enumerate(icon.ICO_SIZES):
        w, h, _, _, planes, bpp, length, offset = struct.unpack("<BBBBHHII", data[6 + 16 * n:22 + 16 * n])
        assert (w or 256) == (h or 256) == want and planes == 1 and bpp == 24
        size, px = _png_pixels(data[offset:offset + length])
        assert size == want
        k = want // 16
        for y in range(want):
            for x in range(want):
                assert px[y][x] == (icon.FG if icon.GRID[y // k][x // k] == "#" else icon.BG)

