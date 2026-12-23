from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import ee
import typer

from . import __version__
from . import assets as A
from . import geometry as G
from . import mosaic as M
from .auth import AuthError, initialise
from .config import ConfigError, load_settings
from .download import export_regions_parallel, infer_dtype, merge_tiles, slugify

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Download preexisting assets or live mosaics from Google Earth Engine as GeoTIFF.",
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"gee-dl {__version__}")
        raise typer.Exit()


@app.callback()
def _main_callback(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    pass


def _setup(verbose: bool, project: Optional[str] = None, high_volume: bool = True) -> None:
    logging.basicConfig(
        level=logging.WARNING if verbose else logging.ERROR,
        format="%(levelname)s %(message)s",
    )
    try:
        initialise(load_settings(project_override=project), high_volume=high_volume)
    except (ConfigError, AuthError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2)


def _regions(bbox, geojson: Optional[Path], id_field: Optional[str]) -> Optional[List[G.Region]]:
    if bbox and geojson:
        raise typer.BadParameter("Use --bbox or --geojson, not both.")
    if bbox:
        return G.from_bbox(bbox)
    if geojson:
        return G.from_geojson(geojson, id_field)
    return None


def _prepare_regions(
    regions: List[G.Region],
    crs: str,
    step: float,
    tile_px: Optional[int],
) -> List[G.Region]:
    if tile_px:
        tiles = G.tile_regions(regions, crs, step, tile_px)
        typer.echo(f"{len(tiles)} tile(s) of {tile_px}x{tile_px} px")
        return tiles
    return [G.snap_region_grid(r, crs, step) for r in regions]


def _execute(
    regions: Sequence[G.Region],
    out: Path,
    prefix: str,
    crs: str,
    step: float,
    make_image: Callable[[G.Region], Optional[ee.Image]],
    *,
    band_names: Optional[Sequence[str]],
    dtype: str,
    nodata: Optional[float],
    chunk: int,
    engine: str,
    workers: int,
    retries: int,
    overwrite: bool,
    merge: bool,
    clean_tiles: bool,
) -> None:
    t0 = time.perf_counter()

    def _log_line(msg: str) -> None:
        is_err = "FAILURE" in msg
        typer.secho(msg, fg=typer.colors.RED if is_err else None, err=is_err)

    paths, failures = export_regions_parallel(
        regions,
        out,
        prefix,
        crs,
        step,
        make_image,
        band_names=band_names,
        dtype=dtype,
        nodata=nodata,
        chunk=chunk,
        engine=engine,
        workers=workers,
        retries=retries,
        overwrite=overwrite,
        on_event=_log_line,
    )

    if failures:
        names = ", ".join(name for name, _ in failures)
        typer.secho(f"{len(failures)} failure(s): {names}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if merge and len(paths) > 1:
        merged_path = out / f"{prefix}_merged.tif"
        t_m = time.perf_counter()
        merge_tiles(paths, merged_path, clean_tiles=clean_tiles)
        typer.echo(
            f"Merged {len(paths)} tile(s) -> {merged_path} "
            f"({merged_path.stat().st_size / 1e6:.2f} MB in {time.perf_counter() - t_m:.2f}s)"
        )

    typer.secho(f"C'est fini. ({time.perf_counter() - t0:.2f}s)", fg=typer.colors.GREEN)


@app.command()
def ls(
    parent: str = typer.Argument(..., help="Image Collection or Folder, e.g. projects/my-project/assets"),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="GEE Cloud project ID (overrides .env)"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """List child assets of a folder or collection."""
    _setup(verbose, project=project)
    for item in A.list_assets(parent):
        typer.echo(f"{item['type']:<17} {item['id']}")


@app.command()
def info(
    asset: str = typer.Argument(..., help="Asset ID"),
    filters: List[str] = typer.Option(None, "--filter", "-f", help="key=value (ImageCollection only)"),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="GEE Cloud project ID (overrides .env)"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Inspect asset type, band names, CRS, and nominal scale."""
    _setup(verbose, project=project)
    loaded = A.load_asset(asset, A.parse_filters(filters))
    proj = loaded.ref_projection.getInfo()
    typer.echo(f"asset : {asset}")
    typer.echo(f"type  : {loaded.kind}")
    typer.echo(f"bands : {', '.join(loaded.band_names)}")
    typer.echo(f"crs   : {proj['crs']}")
    typer.echo(f"scale : {loaded.ref_projection.nominalScale().getInfo():.4g} m")
    if loaded.kind == "IMAGE_COLLECTION":
        col = ee.ImageCollection(asset)
        for key, value in A.parse_filters(filters):
            col = col.filter(ee.Filter.eq(key, value))
        typer.echo(f"images: {col.size().getInfo()}")


@app.command()
def download(
    asset: str = typer.Argument(..., help="Asset ID (Image or ImageCollection)"),
    out: Path = typer.Option(Path("./downloads"), "--out", "-o", help="Output folder"),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="GEE Cloud project ID (overrides .env)"),
    bbox: Optional[Tuple[float, float, float, float]] = typer.Option(
        None, help="MINX MINY MAXX MAXY in EPSG:4326"
    ),
    geojson: Optional[Path] = typer.Option(None, help="GeoJSON; one region (one .tif) per feature"),
    id_field: Optional[str] = typer.Option(None, help="GeoJSON property used in output filenames"),
    buffer: Optional[float] = typer.Option(
        None, help="Meters: replaces each region with a square centered on its centroid"
    ),
    tile_px: Optional[int] = typer.Option(
        None, help="Split each region into N x N pixel tiles aligned to the grid (e.g. 2048)"
    ),
    filters: List[str] = typer.Option(
        None, "--filter", "-f", help="key=value for collections (e.g. -f year=2023)"
    ),
    bands: Optional[str] = typer.Option(None, help="Comma-separated band names"),
    scale: Optional[float] = typer.Option(None, help="Resolution in meters (default: native)"),
    crs: Optional[str] = typer.Option(None, help="Output CRS, e.g. EPSG:4326 (default: native)"),
    dtype: str = typer.Option("auto", help="auto | uint8 | uint16 | uint32 | int16 | int32 | float32"),
    nodata: Optional[float] = typer.Option(None, help="Fill masked pixels with this value"),
    name: Optional[str] = typer.Option(None, help="Output filename prefix (default: derived from asset)"),
    engine: str = typer.Option("direct", help="Download backend: direct (fastest, computePixels) or xee (Xee >= 0.1)"),
    chunk: int = typer.Option(2048, help="Max chunk size in pixels (auto-capped below 48 MB GEE limit)"),
    retries: int = typer.Option(4, help="Retry attempts per region/tile"),
    workers: int = typer.Option(4, help="Concurrent download threads (recommended: 4-8)"),
    merge: bool = typer.Option(False, help="Merge downloaded tiles into a single LZW GeoTIFF"),
    clean_tiles: bool = typer.Option(False, help="Remove individual tile files after --merge"),
    overwrite: bool = typer.Option(False, help="Overwrite existing files"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Download an existing Earth Engine asset to GeoTIFF(s)."""
    _setup(verbose, project=project)

    regions = _regions(bbox, geojson, id_field)
    band_list = [b.strip() for b in bands.split(",") if b.strip()] if bands else None
    loaded = A.load_asset(asset, A.parse_filters(filters), band_list)
    if regions is None:
        typer.secho(
            "Without --bbox/--geojson: using asset footprint (can be huge).",
            fg=typer.colors.YELLOW,
            err=True,
        )
        regions = [G.Region("full", loaded.image.geometry().bounds(1))]
    if buffer:
        regions = [G.buffer_square(r, buffer) for r in regions]

    projection = A.resolve_projection(loaded.ref_projection, crs, scale)
    out_crs, step = G.grid_of(projection)
    regions = _prepare_regions(regions, out_crs, step, tile_px)
    if dtype == "auto":
        dtype = infer_dtype(loaded.image)

    prefix = name or "_".join([slugify(asset)] + [str(v) for _, v in A.parse_filters(filters)])
    typer.echo(
        f"Engine={engine} | bands={','.join(loaded.band_names)} | dtype={dtype} | "
        f"crs={out_crs} | tiles={len(regions)} | workers={workers}"
    )
    _execute(
        regions,
        out,
        prefix,
        out_crs,
        step,
        lambda _r: loaded.image,
        band_names=loaded.band_names,
        dtype=dtype,
        nodata=nodata,
        chunk=chunk,
        engine=engine,
        workers=workers,
        retries=retries,
        overwrite=overwrite,
        merge=merge,
        clean_tiles=clean_tiles,
    )


@app.command()
def mosaic(
    year: int = typer.Option(..., "--year", "-y", help="Initial year"),
    span: int = typer.Option(1, help="Window years (2 = biannual)"),
    out: Path = typer.Option(Path("./downloads"), "--out", "-o", help="Output folder"),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="GEE Cloud project ID (overrides .env)"),
    bbox: Optional[Tuple[float, float, float, float]] = typer.Option(
        None, help="MINX MINY MAXX MAXY in EPSG:4326"
    ),
    geojson: Optional[Path] = typer.Option(None, help="GeoJSON; one region (one .tif) per feature"),
    id_field: Optional[str] = typer.Option(None, help="GeoJSON property used in output filenames"),
    buffer: Optional[float] = typer.Option(
        None, help="Meters: replaces each region with a square centered on its centroid"
    ),
    tile_px: Optional[int] = typer.Option(
        None, help="Split each region into N x N pixel tiles (e.g. 2048). Use for large areas"
    ),
    bands: Optional[str] = typer.Option(
        None,
        help=f"Bands ({','.join(M.BANDS)}). Default: blue,green,red,nir,swir1 (no blue before 2024)",
    ),
    indices: Optional[str] = typer.Option(
        None, help=f"Indices ({','.join(M.INDICES)}). Default: NDVI,MNDWI. Pass '' for none"
    ),
    scale: float = typer.Option(30.0, help="Resolution in meters"),
    crs: str = typer.Option("EPSG:4326", help="Output CRS"),
    dtype: str = typer.Option("uint8", help="GeoTIFF dtype (mosaic is already Byte)"),
    nodata: Optional[float] = typer.Option(0.0, help="Fill masked pixels with this value"),
    name: Optional[str] = typer.Option(None, help="Output filename prefix"),
    engine: str = typer.Option("direct", help="Download backend: direct (fastest, computePixels) or xee (Xee >= 0.1)"),
    chunk: int = typer.Option(1024, help="Max chunk size in pixels (auto-capped below 48 MB GEE limit)"),
    retries: int = typer.Option(4, help="Retry attempts per region/tile"),
    workers: int = typer.Option(4, help="Concurrent download threads"),
    merge: bool = typer.Option(False, help="Merge downloaded tiles into a single LZW GeoTIFF"),
    clean_tiles: bool = typer.Option(False, help="Remove individual tile files after --merge"),
    overwrite: bool = typer.Option(False, help="Overwrite existing files"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Build a live annual Landsat TOA median mosaic and download as GeoTIFF."""
    _setup(verbose, project=project)

    regions = _regions(bbox, geojson, id_field)
    if regions is None:
        raise typer.BadParameter("Provide --bbox or --geojson.")
    try:
        band_list = M.parse_names(bands, M.BANDS, "band") if bands else M.default_bands(year)
        index_list = (
            M.parse_names(indices, M.INDICES, "index")
            if indices is not None
            else list(M.DEFAULT_INDICES)
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc))
    if not band_list:
        raise typer.BadParameter("At least one band is required.")

    if buffer:
        regions = [G.buffer_square(r, buffer) for r in regions]
    if not tile_px and bbox and max(bbox[2] - bbox[0], bbox[3] - bbox[1]) > 2:
        typer.secho(
            "Large area without --tile-px: consider --tile-px 2048 to split into tiles",
            fg=typer.colors.YELLOW,
            err=True,
        )

    projection = ee.Projection(crs).atScale(scale)
    out_crs, step = G.grid_of(projection)
    regions = _prepare_regions(regions, out_crs, step, tile_px)

    start, end = f"{year}-01-01", f"{year + span}-01-01"
    prefix = name or (f"landsat_toa_{year}" if span == 1 else f"landsat_toa_{year}_{year + span - 1}")
    out_bands = list(band_list) + list(index_list)
    typer.echo(
        f"Landsat {'+'.join(M.sensors_for_year(year))} | {start} -> {end} | "
        f"bands={','.join(band_list)} indices={','.join(index_list) or '-'} | "
        f"{out_crs} @ {scale:g} m | engine={engine} | tiles={len(regions)}"
    )

    def make_image(region: G.Region) -> Optional[ee.Image]:
        col = M.landsat_collection(region.geometry, start, end, year)
        if col.size().getInfo() == 0:
            return None
        return M.build_mosaic(col, band_list, index_list)

    _execute(
        regions,
        out,
        prefix,
        out_crs,
        step,
        make_image,
        band_names=out_bands,
        dtype=dtype,
        nodata=nodata,
        chunk=chunk,
        engine=engine,
        workers=workers,
        retries=retries,
        overwrite=overwrite,
        merge=merge,
        clean_tiles=clean_tiles,
    )


if __name__ == "__main__":
    app()
