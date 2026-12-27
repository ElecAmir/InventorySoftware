"""v3.8.9: full part-image dimension cap raised 1400px -> 2000px.

Manually uploaded/pasted photos stay sharper for zoom on the part page.
The thumbnail tier (<=200px in SQLite, parts list) and the 5 MB byte cap
are untouched; already-stored images are not migrated.
"""
import io

import pytest

import main

pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402


def _photo_bytes(width, height):
    """Noisy-enough RGB JPEG so recompression cannot shrink it away."""
    im = Image.new("RGB", (width, height), (240, 245, 255))
    draw = ImageDraw.Draw(im)
    for i in range(0, width, 40):
        draw.line([(i, 0), (width - i, height)],
                  fill=(30 + (i % 200), 90, 200), width=4)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _size(data):
    with Image.open(io.BytesIO(data)) as im:
        return im.size


def test_image_above_cap_is_capped_at_2000_long_side():
    data, mime = main._compress_part_image(_photo_bytes(2600, 1300),
                                           "image/jpeg")
    assert mime == "image/jpeg"
    assert _size(data) == (2000, 1000)


def test_1800px_image_is_kept_at_1800_not_shrunk_to_1400():
    data, mime = main._compress_part_image(_photo_bytes(1800, 900),
                                           "image/jpeg")
    assert mime == "image/jpeg"
    assert _size(data) == (1800, 900)


def test_thumbnail_tier_and_byte_cap_unchanged():
    assert main.PART_IMAGE_THUMB_MAX == 200
    assert main.PART_IMAGE_MAX_BYTES == 5 * 1024 * 1024
    thumb, thumb_mime = main._make_part_image_thumb(
        _photo_bytes(1800, 900), "image/jpeg")
    assert thumb is not None and thumb_mime == "image/jpeg"
    assert max(_size(thumb)) <= 200
