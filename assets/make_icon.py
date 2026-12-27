"""Draw ``sysdelta.ico``: a square before, a square after, and a delta on the second.

The Windows build takes the icon from the committed file (``[tool.bmk.nuitka]`` in
``pyproject.toml``); run ``python assets/make_icon.py`` after changing the drawing. Only the
standard library is used, so the test suite can redraw the icon on every platform and compare.

Every size is drawn on its own rather than scaled down from the largest: all edges lie on
sixteenths of the picture, so the squares stay sharp at 16, 32, 48, 64, 128 and 256 pixels.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import TypeAlias

__all__ = ["ICON_PATH", "SIZES", "build_icon", "draw"]

ICON_PATH = Path(__file__).resolve().with_name("sysdelta.ico")
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)

BLUE = (31, 111, 178)
ORANGE = (240, 138, 36)
WHITE = (255, 255, 255)

# Samples per pixel edge: 6 x 6 per pixel give the slanted sides of the delta 37 shades.
_SAMPLES = 6
# From this size on the icon is stored as a PNG; below it as a bitmap, which every reader knows.
_PNG_FROM = 128

Colour: TypeAlias = tuple[int, int, int]
Box: TypeAlias = tuple[float, float, float, float]

# In sixteenths of the picture: left, top, right, bottom.
_BEFORE: Box = (0, 0, 10, 10)
_AFTER: Box = (6, 6, 16, 16)
_GAP = 1
# The delta's apex and base, and how thick its outline is; small icons get it filled.
_APEX = (11.0, 7.0)
_BASE_Y = 14.5
_HALF_BASE = 4.0
_INNER = 0.45
_FILLED_BELOW = 32


def _in_box(x: float, y: float, box: Box) -> bool:
    left, top, right, bottom = box
    return left <= x < right and top <= y < bottom


def _in_triangle(x: float, y: float, *, scale: float) -> bool:
    """Whether a point lies in the delta, shrunk by ``scale`` towards its centre of mass."""
    centre_y = _APEX[1] + (_BASE_Y - _APEX[1]) * 2 / 3
    height = (_BASE_Y - _APEX[1]) * scale
    top = centre_y - height * 2 / 3
    depth = y - top
    return 0 <= depth < height and abs(x - _APEX[0]) <= _HALF_BASE * scale * depth / height


def _colour_at(x: float, y: float, *, filled: bool) -> Colour | None:
    """The colour at a point given in sixteenths of the picture; None where it is transparent."""
    if _in_box(x, y, _AFTER):
        outline = _in_triangle(x, y, scale=1.0) and (filled or not _in_triangle(x, y, scale=_INNER))
        return WHITE if outline else ORANGE
    left, top, right, bottom = _AFTER
    if _in_box(x, y, (left - _GAP, top - _GAP, right, bottom)):
        return None
    return BLUE if _in_box(x, y, _BEFORE) else None


def _pixel(column: int, row: int, *, size: int) -> tuple[int, int, int, int]:
    """One pixel as red, green, blue, alpha: the mean of its samples."""
    step = 16 / (size * _SAMPLES)
    hits = [
        colour
        for sub_row in range(_SAMPLES)
        for sub_column in range(_SAMPLES)
        if (
            colour := _colour_at(
                (column * _SAMPLES + sub_column + 0.5) * step,
                (row * _SAMPLES + sub_row + 0.5) * step,
                filled=size < _FILLED_BELOW,
            )
        )
        is not None
    ]
    if not hits:
        return (0, 0, 0, 0)
    red, green, blue = (round(sum(colour[channel] for colour in hits) / len(hits)) for channel in range(3))
    return (red, green, blue, round(255 * len(hits) / _SAMPLES**2))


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
        >>> tuple(rows[0][:4]) == (*BLUE, 255)
        True
    """
    return [bytes(value for column in range(size) for value in _pixel(column, row, size=size)) for row in range(size)]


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
