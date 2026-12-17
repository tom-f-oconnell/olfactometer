#!/usr/bin/env python3
"""
Draws the GUI's icon (a flask on a rounded square) to olfactometer/gui_assets, as PNG
and ICO. Pure Python, so no image libraries are needed. Run again only to change it.
"""

import struct
import zlib
from os.path import abspath, dirname, join

OUT_DIR = join(dirname(dirname(abspath(__file__))), 'olfactometer', 'gui_assets')

BACKGROUND = (32, 120, 140)
FOREGROUND = (255, 255, 255)
LIQUID = (120, 210, 200)


def inside_rounded_square(x, y, r=0.18):
    # x, y in [0, 1]
    cx = min(max(x, r), 1 - r)
    cy = min(max(y, r), 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r ** 2


def flask_half_width(y):
    """Half width of the flask at height y (0 top, 1 bottom), or None outside it."""
    if 0.16 <= y < 0.22:
        # lip
        return 0.13
    if 0.22 <= y < 0.42:
        # neck
        return 0.085
    if 0.42 <= y <= 0.84:
        # body, widening to the base
        return 0.085 + (y - 0.42) / (0.84 - 0.42) * (0.31 - 0.085)
    return None


def sample(x, y):
    """Returns RGBA at (x, y) in [0, 1]."""
    if not inside_rounded_square(x, y):
        return (0, 0, 0, 0)

    w = flask_half_width(y)
    if w is not None and abs(x - 0.5) <= w:
        inner = flask_half_width(y)
        # outline thickness
        t = 0.035
        if y > 0.58 and y < 0.84 - t and abs(x - 0.5) <= inner - t:
            return LIQUID + (255,)
        if y > 0.42 + t and y < 0.84 - t and abs(x - 0.5) <= inner - t:
            return BACKGROUND + (255,)
        if 0.22 <= y <= 0.42 and abs(x - 0.5) <= inner - t:
            return BACKGROUND + (255,)
        return FOREGROUND + (255,)

    # bubbles (odor) rising from the flask
    for bx, by, br in ((0.62, 0.10, 0.03), (0.70, 0.17, 0.022), (0.56, 0.05, 0.018)):
        if (x - bx) ** 2 + (y - by) ** 2 <= br ** 2:
            return FOREGROUND + (255,)

    return BACKGROUND + (255,)


def render(size, ss=4):
    rows = []
    n = size * ss
    for py in range(size):
        row = bytearray()
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    c = sample((px * ss + sx + 0.5) / n, (py * ss + sy + 0.5) / n)
                    # premultiplied, so transparent samples don't darken edges
                    a = c[3]
                    acc[0] += c[0] * a
                    acc[1] += c[1] * a
                    acc[2] += c[2] * a
                    acc[3] += a
            a = acc[3]
            if a == 0:
                row += bytes(4)
            else:
                row += bytes([round(acc[0] / a), round(acc[1] / a), round(acc[2] / a),
                    round(a / ss ** 2)
                ])
        rows.append(bytes(row))
    return rows


def png(size):
    rows = render(size)
    raw = b''.join(b'\x00' + r for r in rows)

    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data +
            struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
        )

    return (b'\x89PNG\r\n\x1a\n' +
        chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)) +
        chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')
    )


def ico(pngs):
    """ICO with PNG images (supported since Windows Vista)."""
    header = struct.pack('<HHH', 0, 1, len(pngs))
    entries = b''
    offset = 6 + 16 * len(pngs)
    for size, data in pngs:
        entries += struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32,
            len(data), offset
        )
        offset += len(data)
    return header + entries + b''.join(d for _, d in pngs)


def main():
    images = [(s, png(s)) for s in (16, 32, 48, 64, 128, 256)]
    with open(join(OUT_DIR, 'icon.png'), 'wb') as f:
        f.write(dict(images)[256])
    with open(join(OUT_DIR, 'icon.ico'), 'wb') as f:
        f.write(ico(images))


if __name__ == '__main__':
    main()
