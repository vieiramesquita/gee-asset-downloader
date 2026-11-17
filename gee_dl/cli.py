from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import List, Optional, Tuple

import ee
import typer

from . import assets as A
from . import geometry as G
from . import mosaic as M
from .auth import AuthError, initialise
from .config import ConfigError, load_settings
from .download import export_region, slugify

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="Download preexisting assets or live mosaic from Google Earth Engine as GeoTIFF.")


def _setup(verbose: bool) -> None:
    logging.basicConfig(level=logging.WARNING if verbose else logging.ERROR,
                        format="%(levelname)s %(message)s")
    try:
        initialise(load_settings())
    except (ConfigError, AuthError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2)

@contextlib.contextmanager
def _dask(workers: int):
    if workers <= 0:
        yield
        return
    from dask.distributed import Client, LocalCluster  # lazy: only when requested
    with LocalCluster(processes=False, n_workers=workers, threads_per_worker=2,
                      dashboard_address=":0") as cluster, Client(cluster):
        typer.echo(f"Dask dashboard: {cluster.dashboard_link}")
        yield

def _regions(bbox, geojson: Optional[Path], id_field: Optional[str]) -> Optional[List[G.Region]]:
    if bbox and geojson:
        raise typer.BadParameter("Use --bbox or --geojson, not both")
    if bbox:
        return G.from_bbox(bbox)
    if geojson:
        return G.from_geojson(geojson, id_field)
    return None


def _tiles(regions: List[G.Region], projection: ee.Projection, tile_px: Optional[int]) -> List[G.Region]:
    if not tile_px:
        return regions
    crs, step = G.grid_of(projection)
    tiles = G.tile_regions(regions, crs, step, tile_px)
    typer.echo(f"{len(tiles)} tile(s) of {tile_px}x{tile_px} px")
    return tiles

def _execute(regions, out: Path, prefix: str, projection, make_image: Callable, *,
             dtype: str, nodata: Optional[float], chunk: int, retries: int, overwrite: bool) -> None:
    failures = []
    with_progress = len(regions)
    for i, region in enumerate(regions, 1):
        target = out / f"{prefix}_{region.name}.tif"
        tag = f"[{i}/{with_progress}] {target.name}"
        if target.exists() and not overwrite:
            typer.echo(f"{tag} already exists, skipping")
            continue
        try:
            img = make_image(region)
            if img is None:
                typer.echo(f"{tag} no data, skipping")
                continue
            export_region(img, region.geometry, projection, target, dtype=dtype,
                          aligned=region.aligned, chunk=chunk, nodata=nodata, retries=retries)
        except Exception as exc:  # noqa: BLE001
            failures.append(target.name)
            typer.secho(f"{tag} FAILURE: {exc}", fg=typer.colors.RED, err=True)

    if failures:
        typer.secho(f"{len(failures)} failure(s): {', '.join(failures)}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    typer.secho("C'est fini.", fg=typer.colors.GREEN)



@app.command()
def ls(parent: str = typer.Argument(..., help="Image Collection or Folder, ex.: projects/user-mosaics/assets"),
       verbose: bool = typer.Option(False, "--verbose", "-v")):
    _setup(verbose)
    for item in A.list_assets(parent):
        typer.echo(f"{item['type']:<17} {item['id']}")


@app.command()
def info(asset: str = typer.Argument(..., help="Asset's ID"),
         filters: List[str] = typer.Option(None, "--filter", "-f", help="key=value (only ImageCollection)"),
         verbose: bool = typer.Option(False, "--verbose", "-v")):
    """Assets get info(), return type, bandNames(), projection() and nominalScale()."""
    _setup(verbose)
    loaded = A.load_asset(asset, A.parse_filters(filters))
    proj = loaded.ref_projection.getInfo()
    typer.echo(f"asset : {asset}")
    typer.echo(f"type  : {loaded.kind}")
    typer.echo(f"bands: {', '.join(loaded.image.bandNames().getInfo())}")
    typer.echo(f"crs   : {proj['crs']}")
    typer.echo(f"scale: {loaded.ref_projection.nominalScale().getInfo():.4g} m")
    if loaded.kind == "IMAGE_COLLECTION":
        col = ee.ImageCollection(asset)
        for key, value in A.parse_filters(filters):
            col = col.filter(ee.Filter.eq(key, value))
        typer.echo(f"post filter images: {col.size().getInfo()}")






@app.command()
def download(
    asset: str = typer.Argument(..., help="Asset's ID (Image or ImageCollection)"),
    out: Path = typer.Option(Path("./downloads"), "--out", "-o", help="Output folder"),
    bbox: Optional[Tuple[float, float, float, float]] = typer.Option(
        None, help="MINX MINY MAXX MAXY in EPSG:4326"),
    geojson: Optional[Path] = typer.Option(None, help="GeoJSON; one region (one .tif) per feature"),
    id_field: Optional[str] = typer.Option(None, help="GeoJSON property (i.e. feature_id used in file name"),
    buffer: Optional[float] = typer.Option(
        None, help="Meters: replaces each region with a square centered on the centroid"),
    tile_px: Optional[int] = typer.Option(
        None, help="Divides each region into tiles of N x N pixels aligned to the grid (e.g.: 4096))"),
    filters: List[str] = typer.Option(None, "--filter", "-f",
                                      help="key=value for collections (i.e.: -f year=2023)"),
    bands: Optional[str] = typer.Option(None, help="Bands' names"),
    scale: Optional[float] = typer.Option(None, help="Resolution in meters (default: native)"),
    crs: Optional[str] = typer.Option(None, help="Output CRS , ex.: EPSG:4326 (default: native)"),
    dtype: str = typer.Option("auto", help="auto | uint8 | uint16 | uint32 | int16 | int32 | float32"),
    nodata: Optional[float] = typer.Option(None, help="Fill masked pixels with this value"),
    name: Optional[str] = typer.Option(None, help="File prefix (default: derived from the asset)"),
    chunk: int = typer.Option(512, help="Chunk size (pixels))"),
    retries: int = typer.Option(3, help="Attempts by region"),
    workers: int = typer.Option(0, help="Local Dask Workers (0 = scheduler default)"),
    overwrite: bool = typer.Option(False, help="Overwrite preexistent files"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
):    
    _setup(verbose)
    out=Path("./downloads")/out

    regions = _regions(bbox, geojson, id_field)
    loaded = A.load_asset(asset, A.parse_filters(filters),
                          [b.strip() for b in bands.split(",")] if bands else None)
    if regions is None:
        typer.secho("Without --bbox/--geojson: using asset footprint (can be huge).",
                    fg=typer.colors.YELLOW, err=True)
        regions = [G.Region("full", loaded.image.geometry().bounds(1))]
    if buffer:
        regions = [G.buffer_square(r, buffer) for r in regions]

    projection = A.resolve_projection(loaded.ref_projection, crs, scale)
    regions = _tiles(regions, projection, tile_px)
    if dtype == "auto":
        dtype = infer_dtype(loaded.image)

    prefix = name or "_".join([slugify(asset)] + [str(v) for _, v in A.parse_filters(filters)])
    with _dask(workers):
        _execute(regions, out, prefix, projection, lambda _r: loaded.image,
                 dtype=dtype, nodata=nodata, chunk=chunk, retries=retries, overwrite=overwrite)


@app.command()
def mosaic(
    year: int = typer.Option(..., "--year", "-y", help="Initial year"),
    span: int = typer.Option(1, help="Window years (2 = biannual)"),
    out: Path = typer.Option(Path("./downloads"), "--out", "-o", help="Output folder"),
    bbox: Optional[Tuple[float, float, float, float]] = typer.Option(
        None, help="MINX MINY MAXX MAXY em EPSG:4326 (ex.: countrie bbox)"),
    geojson: Optional[Path] = typer.Option(None, help="GeoJSON; one region (one .tif) per feature"),
    id_field: Optional[str] = typer.Option(None, help="GeoJSON property (i.e. feature_id used in file name"),
    buffer: Optional[float] = typer.Option(
        None, help="Meters: replaces each region with a square centered on the centroid"),
    tile_px: Optional[int] = typer.Option(
        None, help="Divides each region into tiles of N x N pixels (e.g.: 4096). Use for large areas"),
    bands: Optional[str] = typer.Option(
        None, help=f"Bands ({','.join(M.BANDS)}). Default to: "
                   "blue,green,red,nir,swir1 (no blue before 2024)"),
    indices: Optional[str] = typer.Option(
        None, help=f"Índices ({','.join(M.INDICES)}). Default: NDVI,MNDWI. Use '' neather"),
    scale: float = typer.Option(30.0, help="Resolution in meters"),
    crs: str = typer.Option("EPSG:4326", help="Output CRS"),
    dtype: str = typer.Option("uint8", help="GeoTIFF dtype (mosaic already in byte)"),
    nodata: Optional[float] = typer.Option(0.0, help="Fill masked pixels with this value"),
    name: Optional[str] = typer.Option(None, help="File prefix"),
    chunk: int = typer.Option(512, help="Chunk size (pixels)"),
    retries: int = typer.Option(3, help="Tries per region"),
    workers: int = typer.Option(0, help="Workers Dask locais (0 = default scheduler)"),
    overwrite: bool = typer.Option(False, help="Overwrite preexistent files"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
):
    """Generates live annual Landsat TOA mosaic (median) and downloads as GeoTIFF"""
    _setup(verbose)
    out=Path("./downloads")/out
    print(f'out path {out}')

    regions = _regions(bbox, geojson, id_field)
    if regions is None:
        raise typer.BadParameter("Informe --bbox ou --geojson.")
    try:
        band_list = M.parse_names(bands, M.BANDS, "band") if bands else M.default_bands(year)
        index_list = (M.parse_names(indices, M.INDICES, "índice")
                      if indices is not None else list(M.DEFAULT_INDICES))
    except ValueError as exc:
        raise typer.BadParameter(str(exc))
    if not band_list:
        raise typer.BadParameter("At least one channel is necessary.")

    if buffer:
        regions = [G.buffer_square(r, buffer) for r in regions]
    if not tile_px and bbox and max(bbox[2] - bbox[0], bbox[3] - bbox[1]) > 2:
        typer.secho("Large area without --tile-px: consider --tile-px 4096 to split into tiles",
                    fg=typer.colors.YELLOW, err=True)

    projection = ee.Projection(crs).atScale(scale)
    regions = _tiles(regions, projection, tile_px)

    start, end = f"{year}-01-01", f"{year + span}-01-01"
    prefix = name or (f"landsat_toa_{year}" if span == 1 else f"landsat_toa_{year}_{year + span - 1}")
    typer.echo(f"Landsat {'+'.join(M.sensors_for_year(year))} | {start} -> {end} | "
               f"bands={','.join(band_list)} indeces={','.join(index_list) or '-'} | {crs} @ {scale:g} m")

    def make_image(region: G.Region):
        col = M.landsat_collection(region.geometry, start, end, year)
        if col.size().getInfo() == 0:
            return None
        return M.build_mosaic(col, band_list, index_list)

    with _dask(workers):
        _execute(regions, out, prefix, projection, make_image,
                 dtype=dtype, nodata=nodata, chunk=chunk, retries=retries, overwrite=overwrite)

if __name__ == "__main__":
    app()
