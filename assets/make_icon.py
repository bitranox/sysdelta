"""Draw ``sysdelta.ico``: a dark hexagonal cell with a glowing green delta in it.

The Windows build takes the icon from the committed file (``[tool.bmk.nuitka]`` in
``pyproject.toml``); run ``python assets/make_icon.py`` after changing the drawing. Only the
standard library is used, so the test suite can redraw the icon on every platform and compare.

Every size is drawn on its own rather than scaled down from the largest: below 32 pixels the
split rim and the inner line would blur into noise, so a plainer cell with a bigger delta is
drawn there.

A shape is given by its distance function: how far a point lies outside it. That one number gives
both the smooth edge and the glow. The functions use nothing but basic arithmetic and square
roots, which every platform rounds alike; ``exp`` or ``hypot`` could differ in the last digit.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from math import sqrt
from pathlib import Path
from typing import TypeAlias

__all__ = ["ICON_PATH", "SIZES", "build_icon", "draw"]

ICON_PATH = Path(__file__).resolve().with_name("sysdelta.ico")
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)

# From this size on the icon is stored as a PNG; below it as a bitmap, which every reader knows.
_PNG_FROM = 128

Colour: TypeAlias = tuple[int, int, int]
Pixel: TypeAlias = tuple[float, float, float, float]

GLOW = (57, 255, 106)
GREEN = (21, 184, 63)
STEEL = (74, 100, 84)
HULL = (12, 21, 16)
CORE = (7, 24, 12)

_ROOT3 = sqrt(3)


@dataclass(frozen=True, slots=True)
class _Look:
    """The measures of the cell, in 256ths of the picture, counted from its centre.

    A hexagon is measured from the centre to the middle of a side.
    """

    rim_outer: float
    rim_inner: float
    rim_colour: Colour
    # Half the length of a rim plate; None draws the rim in one piece.
    plate: float | None
    # Middle and width of the inner line; None leaves it out.
    line: tuple[float, float] | None
    # From the centre to the middle of a side of the delta, and how thick its outline is.
    delta: float
    stroke: float
    glow: float


_LARGE = _Look(
    rim_outer=109,
    rim_inner=90,
    rim_colour=STEEL,
    plate=46,
    line=(78, 7),
    delta=26,
    stroke=17,
    glow=24,
)
_SMALL = _Look(
    rim_outer=110,
    rim_inner=92,
    rim_colour=GREEN,
    plate=None,
    line=None,
    delta=33,
    stroke=25,
    glow=18,
)
_LARGE_FROM = 32


def _hexagon(x: float, y: float) -> tuple[float, float]:
    """Distance from the centre towards the nearest side, and along that side from its middle."""
    x, y = abs(x), abs(y)
    slanted = (x + _ROOT3 * y) / 2
    return (x, y) if x >= slanted else (slanted, abs(_ROOT3 * x - y) / 2)


def _to_segment(x: float, y: float, start: tuple[float, float], end: tuple[float, float]) -> float:
    """Distance from a point to a straight piece of line."""
    along_x, along_y = end[0] - start[0], end[1] - start[1]
    from_x, from_y = x - start[0], y - start[1]
    share = (from_x * along_x + from_y * along_y) / (along_x * along_x + along_y * along_y)
    share = min(1.0, max(0.0, share))
    off_x, off_y = from_x - share * along_x, from_y - share * along_y
    return sqrt(off_x * off_x + off_y * off_y)


def _to_delta(x: float, y: float, inradius: float) -> float:
    """Distance to the outline of an equilateral triangle around the centre, its tip up."""
    x = abs(x)
    corner = (_ROOT3 * inradius, inradius)
    return min(_to_segment(x, y, (0, -2 * inradius), corner), _to_segment(x, y, (0, inradius), corner))


def _over(below: Pixel, colour: Colour, alpha: float) -> Pixel:
    """Lay a colour over a pixel. The colour values of a pixel are already multiplied by its alpha."""
    keep = 1 - alpha
    red, green, blue = (value * alpha for value in colour)
    return (red + below[0] * keep, green + below[1] * keep, blue + below[2] * keep, alpha + below[3] * keep)


def _pixel(column: int, row: int, *, size: int, look: _Look) -> bytes:
    """One pixel as red, green, blue, alpha."""
    unit = 256 / size
    x, y = (column + 0.5) * unit - 128, (row + 0.5) * unit - 128
    outwards, along = _hexagon(x, y)
    to_delta = _to_delta(x, y, look.delta) - look.stroke / 2

    def cover(distance: float) -> float:
        """How much of the pixel lies inside a shape, by the distance of its middle to the edge."""
        return min(1.0, max(0.0, 0.5 - distance / unit))

    # The gaps between the plates show the hull, which ends a little further in.
    hull_edge = look.rim_outer - (0 if look.plate is None else 6)
    pixel = _over((0.0, 0.0, 0.0, 0.0), HULL, cover(outwards - hull_edge))
    rim = max(outwards - look.rim_outer, look.rim_inner - outwards)
    if look.plate is not None:
        rim = max(rim, along - look.plate)
    pixel = _over(pixel, look.rim_colour, cover(rim))
    if look.line is not None:
        middle, width = look.line
        pixel = _over(pixel, CORE, cover(outwards - middle))
        pixel = _over(pixel, GREEN, cover(abs(outwards - middle) - width / 2))
    fade = min(1.0, max(0.0, 1 - to_delta / look.glow))
    # The glow stays inside the cell: outside it would tint a light background.
    pixel = _over(pixel, GLOW, 0.55 * fade * fade * cover(outwards - look.rim_inner))
    red, green, blue, alpha = _over(pixel, GLOW, cover(to_delta))
    if alpha == 0:
        return bytes(4)
    return bytes((round(red / alpha), round(green / alpha), round(blue / alpha), round(255 * alpha)))


def draw(size: int) -> list[bytes]:
    """Draw the icon at one size.

    Args:
        size: Width and height in pixels.

    Returns:
        The rows from top to bottom, four bytes per pixel (red, green, blue, alpha).

    Examples:
        >>> rows = draw(16)
        >>> len(rows), len(rows[0])
        (16, 64)
        >>> tuple(rows[0][:4])
        (0, 0, 0, 0)
    """
    look = _LARGE if size >= _LARGE_FROM else _SMALL
    return [b"".join(_pixel(column, row, size=size, look=look) for column in range(size)) for row in range(size)]


def _as_bitmap(rows: list[bytes]) -> bytes:
    """An icon's bitmap: header, the rows bottom up as blue, green, red, alpha, and an empty mask."""
    size = len(rows)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = bytearray(b"".join(reversed(rows)))
    pixels[0::4], pixels[2::4] = pixels[2::4], pixels[0::4]
    # Windows takes the transparency from the alpha channel; the mask must still be there.
    mask_row = (size + 31) // 32 * 4
    return header + bytes(pixels) + bytes(mask_row * size)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _as_png(rows: list[bytes]) -> bytes:
    size = len(rows)
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    pixels = zlib.compress(b"".join(b"\0" + row for row in rows), 9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", pixels) + _png_chunk(b"IEND", b"")


def build_icon() -> bytes:
    """Build the icon file with every size of :data:`SIZES`.

    Returns:
        The bytes of an ``.ico`` file.
    """
    images = [_as_png(draw(size)) if size >= _PNG_FROM else _as_bitmap(draw(size)) for size in SIZES]
    offset = 6 + 16 * len(images)
    directory = struct.pack("<HHH", 0, 1, len(images))
    for size, image in zip(SIZES, images, strict=True):
        # 256 does not fit the byte that holds a width or height; 0 stands for it.
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return directory + b"".join(images)


if __name__ == "__main__":
    ICON_PATH.write_bytes(build_icon())
