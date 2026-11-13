from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import List, Optional, Tuple

import ee
import typer

from . import assets as A
from . import geometry as G
from .auth import AuthError, initialise
from .config import ConfigError, load_settings
from .download import export_region, slugify

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="Download preexisting Google Earth Engine assets as GeoTIFF.")


def _setup(verbose: bool) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")
    try:
        initialise(load_settings())
    except (ConfigError, AuthError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2)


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
    """Refion per file"""
    _setup(verbose)

    if bbox and geojson:
        raise typer.BadParameter("Use --bbox or --geojson, not both")

    loaded = A.load_asset(asset, A.parse_filters(filters),
                          [b.strip() for b in bands.split(",")] if bands else None)

    if bbox:
        regions = G.from_bbox(bbox)
    elif geojson:
        regions = G.from_geojson(geojson, id_field)
    else:
        typer.secho("Without --bbox/--geojson: using asset footprint (can be huge)",
                    fg=typer.colors.YELLOW, err=True)
        regions = [G.Region("full", loaded.image.geometry().bounds(1))]
    if buffer:
        regions = [G.buffer_square(r, buffer) for r in regions]

    projection = A.resolve_projection(loaded.ref_projection, crs, scale)

    prefix = name or "_".join([slugify(asset)] + [str(v) for _, v in A.parse_filters(filters)])

    cluster_ctx = contextlib.nullcontext()
    if workers > 0:
        from dask.distributed import Client, LocalCluster  # import tardio: só se pedido
        cluster = LocalCluster(processes=False, n_workers=workers, threads_per_worker=2,
                               dashboard_address=":0")
        cluster_ctx = contextlib.ExitStack()
        cluster_ctx.enter_context(cluster)
        cluster_ctx.enter_context(Client(cluster))
        typer.echo(f"Dask dashboard: {cluster.dashboard_link}")

    failures = []
    with cluster_ctx:
        for i, region in enumerate(regions, 1):
            target = out / f"{prefix}_{region.name}.tif"
            tag = f"[{i}/{len(regions)}] {target.name}"
            if target.exists() and not overwrite:
                typer.echo(f"{tag} already exists, skiping")
                continue
            typer.echo(f"{tag} downloading")
            try:
                export_region(loaded.image, region.geometry, projection, target,
                              dtype=dtype, chunk=chunk, nodata=nodata, retries=retries)
            except Exception as exc:  # noqa: BLE001
                failures.append(target.name)
                typer.secho(f"{tag} FAILED: {exc}", fg=typer.colors.RED, err=True)

    if failures:
        typer.secho(f"{len(failures)} failure(s): {', '.join(failures)}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    typer.secho("C'est fini.", fg=typer.colors.GREEN)


if __name__ == "__main__":
    app()
