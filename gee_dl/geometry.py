from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

import ee
from pyproj import Transformer


@dataclass
class Region:
    name: str
    geometry: ee.Geometry
    bbox: Optional[BBox] = None
    aligned: bool = False


def from_bbox(bbox: Sequence[float]) -> List[Region]:
    minx, miny, maxx, maxy = bbox
    geom = ee.Geometry.Rectangle([minx, miny, maxx, maxy], proj="EPSG:4326", geodesic=False)
    return [Region("bbox", geom)]


def from_geojson(path: Path, id_field: Optional[str] = None) -> List[Region]:
    data = json.loads(Path(path).read_text())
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
    """(crs, pixel size in CRS units) of an export projection."""
    info = projection.getInfo()
    return info["crs"], abs(info["transform"][0])


def region_bbox(region: Region) -> BBox:
    if region.bbox:
        return region.bbox
    ring = region.geometry.bounds(1, proj="EPSG:4326").coordinates().getInfo()[0]
    xs, ys = zip(*ring)
    return (min(xs), min(ys), max(xs), max(ys))


def tile_bbox(bbox: BBox, crs: str, step: float, tile_px: int, prefix: str = "") -> List[Region]:
    """
    Split a lon/lat bbox into tiles of tile_px x tile_px pixels on the export grid
    (anchored at 0,0, same as snap_geometry). Tiles share exact edges, so they mosaic seamlessly.
    Ordered north -> south, west -> east; named r{row}c{col}.
    """
    minx, miny, maxx, maxy = bbox
    n = 21  # densify edges so projected bounds are not underestimated
    lons = [minx + (maxx - minx) * i / (n - 1) for i in range(n)]
    lats = [miny + (maxy - miny) * i / (n - 1) for i in range(n)]
    pts = ([(x, miny) for x in lons] + [(x, maxy) for x in lons]
           + [(minx, y) for y in lats] + [(maxx, y) for y in lats])
    xs, ys = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(
        [p[0] for p in pts], [p[1] for p in pts])

    ix0, ix1 = math.floor(min(xs) / step), math.ceil(max(xs) / step)
    iy0, iy1 = math.floor(min(ys) / step), math.ceil(max(ys) / step)

    regions = []
    for r, top in enumerate(range(iy1, iy0, -tile_px)):
        bottom = max(top - tile_px, iy0)
        for c, left in enumerate(range(ix0, ix1, tile_px)):
            right = min(left + tile_px, ix1)
            geom = ee.Geometry.Rectangle(
                [left * step, bottom * step, right * step, top * step], proj=crs, geodesic=False)
            name = f"r{r:03d}c{c:03d}"
            regions.append(Region(f"{prefix}_{name}" if prefix else name, geom, aligned=True))
    return regions


def tile_regions(regions: Sequence[Region], crs: str, step: float, tile_px: int) -> List[Region]:
    tiles: List[Region] = []
    for region in regions:
        tiles.extend(tile_bbox(region_bbox(region), crs, step, tile_px, prefix=region.name))
    return tiles


def snap_geometry(geom: ee.Geometry, target_crs: str, step: float) -> ee.Geometry:
    """
    Prevents sub-pixel shifts between xee patches. `step` is in CRS units.
    """
    ring = geom.bounds(0.01, proj="EPSG:4326").coordinates().getInfo()[0]
    lons, lats = zip(*ring)
    xs, ys = Transformer.from_crs("EPSG:4326", target_crs, always_xy=True).transform(lons, lats)

    x0 = math.floor(min(xs) / step) * step
    y0 = math.floor(min(ys) / step) * step
    x1 = math.ceil(max(xs) / step) * step
    y1 = math.ceil(max(ys) / step) * step
    return ee.Geometry.Rectangle([x0, y0, x1, y1], proj=target_crs, geodesic=False)
