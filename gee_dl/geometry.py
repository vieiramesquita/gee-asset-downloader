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
