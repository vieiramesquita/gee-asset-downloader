"""Download ee.Image regions to tiled LZW GeoTIFF via direct computePixels or Xee >= 0.1.0."""
from __future__ import annotations

import logging
import math
import os
import random
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import ee
import numpy as np
import rasterio
import rioxarray  # noqa: F401
import xarray as xr
from affine import Affine

from .geometry import PixelGrid, Region, snap_region_grid

log = logging.getLogger(__name__)

# Earth Engine computePixels hard payload limit is 48 MB; keep safe margin at 42 MB
SAFE_REQUEST_BYTES = 42 * 1024 * 1024

_DTYPE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "float32": 4,
    "float64": 8,
}

_EE_CASTERS = {
    "uint8": lambda img: img.toUint8(),
    "int8": lambda img: img.toInt8(),
    "uint16": lambda img: img.toUint16(),
    "int16": lambda img: img.toInt16(),
    "uint32": lambda img: img.toUint32(),
    "int32": lambda img: img.toInt32(),
    "float32": lambda img: img.toFloat(),
    "float64": lambda img: img.toDouble(),
}


def slugify(asset_id: str, parts: int = 2) -> str:
    tail = asset_id.strip("/").split("/")[-parts:]
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", "_".join(tail))


def infer_dtype(img: ee.Image) -> str:
    """Choose the smallest dtype that supports all bands, based on the asset types."""
    types = img.bandTypes().getInfo()
    lo, hi, is_float = 0, 0, False
    for t in types.values():
        if t.get("precision") in ("float", "double"):
            is_float = True
        lo = min(lo, t.get("min", 0))
        hi = max(hi, t.get("max", 0))
    if is_float:
        return "float32"
    if lo >= 0:
        return "uint8" if hi <= 255 else "uint16" if hi <= 65535 else "uint32"
    return "int16" if (lo >= -32768 and hi <= 32767) else "int32"


def safe_chunk_size(requested_chunk: int, n_bands: int, dtype: str) -> int:
    """Cap spatial chunk size so each computePixels call stays safely under EE's 48 MB limit."""
    # Account for EE wire mask byte per band + potential float32 promotion in Xee
    bytes_per_px = max(1, n_bands) * (_DTYPE_BYTES.get(dtype, 4) + 1)
    max_side = int(math.sqrt(SAFE_REQUEST_BYTES / bytes_per_px))
    # Snap down to multiple of 128 (minimum 128)
    safe_side = max(128, (max_side // 128) * 128)
    return min(requested_chunk, safe_side)


def _prepare_ee_image(img: ee.Image, dtype: str, nodata: Optional[float]) -> ee.Image:
    """Apply optional nodata unmasking and server-side cast before pixel transfer."""
    out = img
    if nodata is not None:
        out = out.unmask(nodata)
    caster = _EE_CASTERS.get(dtype)
    if caster is not None:
        out = caster(out)
    return out


def _export_direct(
    img: ee.Image,
    grid: PixelGrid,
    out_partial: Path,
    *,
    band_names: Sequence[str],
    dtype: str,
    nodata: Optional[float],
    chunk: int,
) -> None:
    """Fast direct ee.data.computePixels -> rasterio (zero Xee/xarray metadata RPC per tile).

    Automatically subdivides into sub-windows when the tile exceeds SAFE_REQUEST_BYTES.
    """
    w, h = grid.shape_2d
    a, b, c, d, e, f = grid.crs_transform
    n_bands = len(band_names)
    eff_chunk = safe_chunk_size(chunk, n_bands, dtype)
    prepared = _prepare_ee_image(img, dtype, nodata)

    arr = np.empty((n_bands, h, w), dtype=dtype)

    for y0 in range(0, h, eff_chunk):
        sub_h = min(eff_chunk, h - y0)
        for x0 in range(0, w, eff_chunk):
            sub_w = min(eff_chunk, w - x0)
            req = {
                "expression": prepared,
                "fileFormat": "NUMPY_NDARRAY",
                "bandIds": list(band_names),
                "grid": {
                    "dimensions": {"width": sub_w, "height": sub_h},
                    "affineTransform": {
                        "scaleX": a,
                        "shearX": b,
                        "translateX": c + x0 * a,
                        "shearY": d,
                        "scaleY": e,
                        "translateY": f + y0 * e,
                    },
                    "crsCode": grid.crs,
                },
            }
            raw = ee.data.computePixels(req)
            for bi, bname in enumerate(band_names):
                band_data = raw[bname]
                if nodata is not None and np.issubdtype(band_data.dtype, np.floating):
                    band_data = np.where(np.isnan(band_data), nodata, band_data)
                arr[bi, y0 : y0 + sub_h, x0 : x0 + sub_w] = band_data.astype(dtype, copy=False)

    profile = {
        "driver": "GTiff",
        "height": h,
        "width": w,
        "count": n_bands,
        "dtype": dtype,
        "crs": grid.crs,
        "transform": Affine(a, b, c, d, e, f),
        "compress": "LZW",
        "predictor": 3 if dtype.startswith("float") else 2,
        "tiled": True,
        "BIGTIFF": "IF_SAFER",
    }
    if nodata is not None:
        profile["nodata"] = nodata

    with rasterio.open(out_partial, "w", **profile) as dst:
        dst.write(arr)
        dst.descriptions = tuple(band_names)


def _export_xee(
    img: ee.Image,
    grid: PixelGrid,
    out_partial: Path,
    *,
    band_names: Sequence[str],
    dtype: str,
    nodata: Optional[float],
    chunk: int,
) -> None:
    """Download using Xee >= 0.1.0 explicit pixel grid API (CF-standard time, y, x north-up)."""
    n_bands = len(band_names)
    # Xee promotes masked bands to float32 in memory; size chunks conservatively for float32
    eff_chunk = safe_chunk_size(chunk, n_bands, "float32")
    prepared = _prepare_ee_image(img, dtype, nodata).set("system:time_start", 0)

    ds = xr.open_dataset(
        ee.ImageCollection([prepared]),
        engine="ee",
        crs=grid.crs,
        crs_transform=grid.crs_transform,
        shape_2d=grid.shape_2d,
        chunks={"time": 1, "y": eff_chunk, "x": eff_chunk},
    ).isel(time=0)

    arrays = []
    for bname in band_names:
        arr = ds[bname].to_numpy()
        if np.issubdtype(arr.dtype, np.floating):
            if nodata is not None:
                arr = np.where(np.isnan(arr), nodata, arr)
            if not dtype.startswith("float"):
                arr = np.rint(arr)
        arrays.append(arr.astype(dtype, copy=False))

    stacked = np.stack(arrays, axis=0)
    out_da = xr.DataArray(
        stacked,
        dims=("band", "y", "x"),
        coords={"band": list(band_names), "y": ds["y"].values, "x": ds["x"].values},
    )
    out_da = out_da.rio.write_crs(grid.crs)
    out_da = out_da.rio.write_transform(Affine(*grid.crs_transform))
    if nodata is not None:
        out_da = out_da.rio.write_nodata(nodata)

    out_da.rio.to_raster(
        out_partial,
        driver="GTiff",
        dtype=dtype,
        compress="LZW",
        predictor=3 if dtype.startswith("float") else 2,
        tiled=True,
        BIGTIFF="IF_SAFER",
    )


def export_region(
    img: ee.Image,
    region: Region,
    crs: str,
    step: float,
    out_path: Path,
    *,
    band_names: Optional[Sequence[str]] = None,
    dtype: str = "auto",
    chunk: int = 2048,
    nodata: Optional[float] = None,
    engine: str = "direct",
    retries: int = 4,
    wait_time: float = 2.0,
) -> Path:
    """Download a single Region to an LZW tiled GeoTIFF with atomic write & exponential backoff."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    partial = out_path.with_name(out_path.name + ".partial")

    aligned_region = snap_region_grid(region, crs, step)
    assert aligned_region.grid is not None
    if dtype == "auto":
        dtype = infer_dtype(img)
    resolved_bands = list(band_names) if band_names else img.bandNames().getInfo()

    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            if engine == "direct":
                _export_direct(
                    img,
                    aligned_region.grid,
                    partial,
                    band_names=resolved_bands,
                    dtype=dtype,
                    nodata=nodata,
                    chunk=chunk,
                )
            elif engine == "xee":
                _export_xee(
                    img,
                    aligned_region.grid,
                    partial,
                    band_names=resolved_bands,
                    dtype=dtype,
                    nodata=nodata,
                    chunk=chunk,
                )
            else:
                raise ValueError(f"Unknown engine '{engine}'. Use 'direct' or 'xee'.")

            os.replace(partial, out_path)
            return out_path
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if partial.exists():
                partial.unlink()
            msg = str(exc)
            is_quota = ("429" in msg) or ("Quota" in msg) or ("Too Many Requests" in msg)
            sleep_s = (wait_time * (2 ** (attempt - 1))) * (2.0 if is_quota else 1.0)
            sleep_s += random.uniform(0.2, 1.0)
            log.warning(
                "Attempt %d/%d failed for %s (retry in %.1fs): %s",
                attempt,
                retries,
                out_path.name,
                sleep_s,
                exc,
            )
            if attempt < retries:
                time.sleep(sleep_s)

    raise RuntimeError(f"Download error for {out_path.name}: {last_exc}")


def export_regions_parallel(
    regions: Sequence[Region],
    out_dir: Path,
    prefix: str,
    crs: str,
    step: float,
    make_image: Callable[[Region], Optional[ee.Image]],
    *,
    band_names: Optional[Sequence[str]] = None,
    dtype: str = "auto",
    nodata: Optional[float] = None,
    chunk: int = 2048,
    engine: str = "direct",
    workers: int = 4,
    retries: int = 4,
    overwrite: bool = False,
    on_event: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Path], List[Tuple[str, str]]]:
    """Download multiple regions concurrently using a ThreadPoolExecutor."""
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(regions)
    succeeded_by_idx: dict[int, Path] = {}
    failures: List[Tuple[str, str]] = []
    pending: List[Tuple[int, Region, Path]] = []

    def emit(msg: str) -> None:
        if on_event:
            on_event(msg)

    for idx, region in enumerate(regions):
        target = out_dir / f"{prefix}_{region.name}.tif"
        if target.exists() and not overwrite:
            emit(f"[{idx + 1}/{total}] {target.name} already exists, skipping")
            succeeded_by_idx[idx] = target
        else:
            pending.append((idx, region, target))

    def _run_one(idx: int, region: Region, target: Path) -> Tuple[int, Path, Optional[str], float]:
        t0 = time.perf_counter()
        img = make_image(region)
        if img is None:
            return idx, target, "NO_DATA", 0.0
        export_region(
            img,
            region,
            crs,
            step,
            target,
            band_names=band_names,
            dtype=dtype,
            chunk=chunk,
            nodata=nodata,
            engine=engine,
            retries=retries,
        )
        return idx, target, None, time.perf_counter() - t0

    if pending:
        done = total - len(pending)
        max_w = max(1, workers)
        if max_w == 1:
            for idx, region, target in pending:
                done += 1
                try:
                    _, tgt, flag, dt = _run_one(idx, region, target)
                    if flag == "NO_DATA":
                        emit(f"[{done}/{total}] {tgt.name} no data, skipping")
                    else:
                        succeeded_by_idx[idx] = tgt
                        emit(f"[{done}/{total}] OK {tgt.name} ({dt:.2f}s, {tgt.stat().st_size / 1024:.1f} KB)")
                except Exception as exc:  # noqa: BLE001
                    failures.append((target.name, str(exc)))
                    emit(f"[{done}/{total}] FAILURE {target.name}: {exc}")
        else:
            with ThreadPoolExecutor(max_workers=max_w) as pool:
                fmap = {pool.submit(_run_one, idx, region, target): (idx, target) for idx, region, target in pending}
                for fut in as_completed(fmap):
                    idx, target = fmap[fut]
                    done += 1
                    try:
                        _, tgt, flag, dt = fut.result()
                        if flag == "NO_DATA":
                            emit(f"[{done}/{total}] {tgt.name} no data, skipping")
                        else:
                            succeeded_by_idx[idx] = tgt
                            emit(f"[{done}/{total}] OK {tgt.name} ({dt:.2f}s, {tgt.stat().st_size / 1024:.1f} KB)")
                    except Exception as exc:  # noqa: BLE001
                        failures.append((target.name, str(exc)))
                        emit(f"[{done}/{total}] FAILURE {target.name}: {exc}")

    ordered_paths = [succeeded_by_idx[i] for i in range(total) if i in succeeded_by_idx]
    return ordered_paths, failures


def merge_tiles(tile_paths: Sequence[Path], out_tif: Path, *, clean_tiles: bool = False) -> Path:
    """Stitch aligned tiles into a single LZW tiled GeoTIFF via GDAL (or rasterio fallback)."""
    if not tile_paths:
        raise ValueError("No tile paths provided to merge.")

    out_tif = Path(out_tif)
    out_tif.parent.mkdir(parents=True, exist_ok=True)
    partial = out_tif.with_name(out_tif.name + ".partial")

    if shutil.which("gdalbuildvrt") and shutil.which("gdal_translate"):
        vrt = out_tif.with_suffix(".vrt")
        subprocess.run(
            ["gdalbuildvrt", "-overwrite", str(vrt), *[str(p) for p in tile_paths]],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with rasterio.open(tile_paths[0]) as src:
            predictor = "3" if src.dtypes[0].startswith("float") else "2"
        subprocess.run(
            [
                "gdal_translate",
                "-of", "GTiff",
                "-co", "COMPRESS=LZW",
                "-co", f"PREDICTOR={predictor}",
                "-co", "TILED=YES",
                "-co", "BIGTIFF=IF_SAFER",
                str(vrt),
                str(partial),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        os.replace(partial, out_tif)
        if clean_tiles and vrt.exists():
            vrt.unlink()
    else:
        from rasterio.merge import merge as rio_merge

        datasets = [rasterio.open(p) for p in tile_paths]
        try:
            mosaic, out_trans = rio_merge(datasets)
            profile = datasets[0].profile.copy()
            profile.update(
                driver="GTiff",
                height=mosaic.shape[1],
                width=mosaic.shape[2],
                transform=out_trans,
                compress="LZW",
                predictor=3 if profile["dtype"].startswith("float") else 2,
                tiled=True,
                BIGTIFF="IF_SAFER",
            )
            with rasterio.open(partial, "w", **profile) as dst:
                dst.write(mosaic)
            os.replace(partial, out_tif)
        finally:
            for ds in datasets:
                ds.close()

    if clean_tiles:
        for p in tile_paths:
            if p.exists() and p.resolve() != out_tif.resolve():
                p.unlink()

    return out_tif
