from __future__ import annotations

import math

import pytest

from gee_dl.download import safe_chunk_size, slugify
from gee_dl.geometry import PixelGrid, _projected_pixel_bounds, tile_bbox


def test_slugify():
    assert slugify("projects/my-proj/assets/my_img") == "assets_my_img"
    assert slugify("a/b/c d", parts=2) == "b_c-d"


def test_safe_chunk_size_respects_payload_limit():
    # 1-band uint8: 2 bytes/px (1 data + 1 mask) -> 2048 fits easily
    assert safe_chunk_size(2048, n_bands=1, dtype="uint8") == 2048
    # 10-band float32: 50 bytes/px -> must cap well below 2048 (~896)
    capped = safe_chunk_size(2048, n_bands=10, dtype="float32")
    assert 128 <= capped < 1024
    assert capped * capped * 10 * 5 <= 42 * 1024 * 1024


def test_tile_bbox_pixel_alignment_and_seamless_edges():
    step = 0.00026949458523585647
    bbox = (-48.85726, -16.72516, -47.03755, -15.06555)
    ix0, iy0, ix1, iy1 = _projected_pixel_bounds(bbox, "EPSG:4326", step)
    expected_w = ix1 - ix0
    expected_h = iy1 - iy0

    # Avoid calling ee.Geometry.Rectangle in pure unit test by monkeypatching ee.Geometry.Rectangle
    import ee

    orig = ee.Geometry.Rectangle
    ee.Geometry.Rectangle = staticmethod(lambda coords, **kw: {"coords": coords, **kw})
    try:
        tiles = tile_bbox(bbox, "EPSG:4326", step, tile_px=2048, prefix="T221071")
    finally:
        ee.Geometry.Rectangle = orig

    assert len(tiles) == 16  # 4 cols x 4 rows for ~6754 x 6160 px
    for t in tiles:
        assert t.aligned is True
        assert isinstance(t.grid, PixelGrid)
        a, b, c, d, e, f = t.grid.crs_transform
        assert a == pytest.approx(step)
        assert e == pytest.approx(-step)
        assert b == 0.0 and d == 0.0

    # Total width across first row and total height down first column match exact pixel bounds
    row0 = [t for t in tiles if "_r000c" in t.name]
    col0 = [t for t in tiles if t.name.endswith("c000")]
    assert sum(t.grid.shape_2d[0] for t in row0) == expected_w
    assert sum(t.grid.shape_2d[1] for t in col0) == expected_h

    # Adjacent horizontal tiles share exact x boundary
    for left, right in zip(row0, row0[1:]):
        left_x_end = left.grid.crs_transform[2] + left.grid.shape_2d[0] * step
        right_x_start = right.grid.crs_transform[2]
        assert math.isclose(left_x_end, right_x_start, abs_tol=1e-12)
