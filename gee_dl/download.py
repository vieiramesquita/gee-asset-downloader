"""Download de uma ee.Image numa região para GeoTIFF (xee -> xarray -> rioxarray)."""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

import ee
import rioxarray  # noqa: F401  (register .rio access)
import xarray

from .geometry import snap_geometry

log = logging.getLogger(__name__)


def slugify(asset_id: str, parts: int = 2) -> str:
    tail = asset_id.strip("/").split("/")[-parts:]
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", "_".join(tail))


def infer_dtype(img: ee.Image) -> str:
    """Choose the smallest dtype that supports all bands, based on the asset types."""
    types = img.bandTypes().getInfo()
    lo, hi, is_float = 0, 0, False
    for t in types.values():
        if t.get("precision") == "float":
            is_float = True
        lo = min(lo, t.get("min", 0))
        hi = max(hi, t.get("max", 0))
    if is_float:
        return "float32"
    if lo >= 0:
        return "uint8" if hi <= 255 else "uint16" if hi <= 65535 else "uint32"
    return "int16" if (lo >= -32768 and hi <= 32767) else "int32"


def _open_dataset(img: ee.Image, projection: ee.Projection, geometry: ee.Geometry,
                  crs: str, chunk: int) -> xarray.Dataset:
    # xee use lon/lat in EPSG:4326 and X/Y in projected CRS
    spatial = {"lon": chunk, "lat": chunk} if crs.upper() == "EPSG:4326" else {"X": chunk, "Y": chunk}
    ds = xarray.open_dataset(
        ee.ImageCollection([img]),
        engine="ee",
        projection=projection,
        geometry=geometry,
        chunks={"time": 1, **spatial},
    ).isel(time=0)

    rename = {k: v for k, v in {"lon": "x", "X": "x", "lat": "y", "Y": "y"}.items() if k in ds.dims}
    ds = ds.rename(rename).transpose("y", "x")
    if ds["y"].size > 1 and ds["y"].values[0] < ds["y"].values[-1]:  # north->south
        ds = ds.sortby("y", ascending=False)
    return ds.rio.write_crs(crs)


def export_region(
    img: ee.Image,
    region_geom: ee.Geometry,
    projection: ee.Projection,
    out_path: Path,
    *,
    dtype: str = "auto",
    chunk: int = 512,
    nodata: Optional[float] = None,
    aligned: bool = False,
    retries: int = 3,
    wait_time: float = 2.0,
) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    partial = out_path.with_name(out_path.name + ".partial")

    pinfo = projection.getInfo()
    crs = pinfo["crs"]
    step = abs(pinfo["transform"][0])
    geometry = snap_geometry(region_geom, crs, step)
    if dtype == "auto":
        dtype = infer_dtype(img)

    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            ds = _open_dataset(img, projection, geometry, crs, chunk)
            if nodata is not None:
                ds = ds.fillna(nodata).map(lambda da: da.rio.write_nodata(nodata))
            ds.rio.to_raster(
                partial,
                driver="GTiff",
                dtype=dtype,
                compress="LZW",
                predictor=3 if dtype.startswith("float") else 2,
                tiled=True,
                BIGTIFF="IF_SAFER",
            )
            os.replace(partial, out_path)
            return out_path
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log.warning("Attempt %d/%d failled for %s: %s", attempt, retries, out_path.name, exc)
            if partial.exists():
                partial.unlink()
            time.sleep(wait_time * attempt)
    raise RuntimeError(f"Download error for {out_path.name}: {last_exc}")
