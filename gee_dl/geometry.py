from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import ee
from pyproj import Transformer

BBox = Tuple[float, float, float, float]
AffineTuple = Tuple[float, float, float, float, float, float]


@dataclass(frozen=True)
class PixelGrid:
    """Explicit north-up pixel grid compatible with Xee >= 0.1.0 and ee.data.computePixels."""
    crs: str
    crs_transform: AffineTuple  # (a, b, c, d, e, f)
    shape_2d: Tuple[int, int]   # (width, height)


@dataclass
class Region:
    name: str
    geometry: ee.Geometry
    bbox: Optional[BBox] = None
    grid: Optional[PixelGrid] = None
    aligned: bool = False


def from_bbox(bbox: Sequence[float]) -> List[Region]:
    minx, miny, maxx, maxy = map(float, bbox)
    geom = ee.Geometry.Rectangle([minx, miny, maxx, maxy], proj="EPSG:4326", geodesic=False)
    return [Region("bbox", geom, bbox=(minx, miny, maxx, maxy))]


def from_geojson(path: Path, id_field: Optional[str] = None) -> List[Region]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    kind = data.get("type")
    if kind == "FeatureCollection":
        feats = data["features"]
    elif kind == "Feature":
        feats = [data]
    else:
        feats = [{"type": "Feature", "properties": {}, "geometry": data}]

    regions = []
    for i, feat in enumerate(feats):
        props = feat.get("properties") or {}
        if id_field:
            if id_field not in props:
                raise KeyError(f"Feature {i} does not have the property '{id_field}'.")
            name = str(props[id_field])
        else:
            name = str(i)
        regions.append(Region(name, ee.Geometry(feat["geometry"], None, False)))
    return regions


def buffer_square(region: Region, distance_m: float) -> Region:
    box = region.geometry.centroid(1).buffer(distance_m, 1).bounds(1)
    return Region(region.name, box)


def grid_of(projection: ee.Projection) -> Tuple[str, float]:
    """Query EE once for (crs, pixel size in CRS units) of an export projection."""
    info = projection.getInfo()
    return info["crs"], abs(float(info["transform"][0]))


def region_bbox(region: Region) -> BBox:
    if region.bbox:
        return region.bbox
    ring = region.geometry.bounds(1, proj="EPSG:4326").coordinates().getInfo()[0]
    xs, ys = zip(*ring)
    return (min(xs), min(ys), max(xs), max(ys))


def _projected_pixel_bounds(bbox: BBox, crs: str, step: float) -> Tuple[int, int, int, int]:
    """Transform an EPSG:4326 bbox to target CRS and snap to integer pixel indices anchored at (0,0)."""
    minx, miny, maxx, maxy = bbox
    n = 21  # densify edges so projected bounds are not underestimated
    lons = [minx + (maxx - minx) * i / (n - 1) for i in range(n)]
    lats = [miny + (maxy - miny) * i / (n - 1) for i in range(n)]
    pts = (
        [(x, miny) for x in lons]
        + [(x, maxy) for x in lons]
        + [(minx, y) for y in lats]
        + [(maxx, y) for y in lats]
    )
    if crs.upper() == "EPSG:4326":
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    else:
        xs, ys = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(
            [p[0] for p in pts], [p[1] for p in pts]
        )

    ix0, ix1 = math.floor(min(xs) / step), math.ceil(max(xs) / step)
    iy0, iy1 = math.floor(min(ys) / step), math.ceil(max(ys) / step)
    return ix0, iy0, ix1, iy1


def snap_region_grid(region: Region, crs: str, step: float) -> Region:
    """Attach an exact pixel-aligned north-up PixelGrid to a Region (no sub-pixel or 1-row drift)."""
    if region.grid is not None and region.aligned:
        return region
    bbox = region_bbox(region)
    ix0, iy0, ix1, iy1 = _projected_pixel_bounds(bbox, crs, step)
    width = max(1, ix1 - ix0)
    height = max(1, iy1 - iy0)
    transform: AffineTuple = (step, 0.0, ix0 * step, 0.0, -step, iy1 * step)
    geom = ee.Geometry.Rectangle([ix0 * step, iy0 * step, ix1 * step, iy1 * step], proj=crs, geodesic=False)
    grid = PixelGrid(crs=crs, crs_transform=transform, shape_2d=(width, height))
    return Region(region.name, geom, bbox=bbox, grid=grid, aligned=True)


def tile_bbox(bbox: BBox, crs: str, step: float, tile_px: int, prefix: str = "") -> List[Region]:
    """Split a lon/lat bbox into exact pixel-aligned tiles of tile_px x tile_px pixels.

    Anchored at (0, 0) with exact north-up Affine transforms so tiles stitch seamlessly
    without sub-pixel shifts or spurious 1-pixel overlaps/nodata rows.
    Ordered north -> south, west -> east; named r{row}c{col}.
    """
    ix0, iy0, ix1, iy1 = _projected_pixel_bounds(bbox, crs, step)

    regions: List[Region] = []
    for r, top in enumerate(range(iy1, iy0, -tile_px)):
        bottom = max(top - tile_px, iy0)
        height = top - bottom
        for c, left in enumerate(range(ix0, ix1, tile_px)):
            right = min(left + tile_px, ix1)
            width = right - left
            transform: AffineTuple = (step, 0.0, left * step, 0.0, -step, top * step)
            geom = ee.Geometry.Rectangle(
                [left * step, bottom * step, right * step, top * step],
                proj=crs,
                geodesic=False,
            )
            grid = PixelGrid(crs=crs, crs_transform=transform, shape_2d=(width, height))
            name = f"r{r:03d}c{c:03d}"
            regions.append(Region(f"{prefix}_{name}" if prefix else name, geom, grid=grid, aligned=True))
    return regions


def tile_regions(regions: Sequence[Region], crs: str, step: float, tile_px: int) -> List[Region]:
    tiles: List[Region] = []
    for region in regions:
        tiles.extend(tile_bbox(region_bbox(region), crs, step, tile_px, prefix=region.name))
    return tiles
