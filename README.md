# Google Earth Engine Dowloader CLI (gee-dl)

Python CLI that **downloads assets that already exist in Google Earth Engine (GEE)** as GeoTIFFs (LZW-compressed, tiled).
Two modes: `download` reads an existing `Image`/`ImageCollection` and exports it region by region; `mosaic` builds a Landsat TOA annual mosaic **live** in GEE for a bounding box and exports it as tiles.

## Main libraries

| Library | Role in the project |
|---|---|
| **earthengine-api (`ee`)** | Service-account authentication, asset reading, filters, `mosaic()` and projection handling. |
| **xee** | xarray engine for Earth Engine (`engine="ee"`): opens the image as a lazy `xarray.Dataset` straight from the API, with no export to Drive/GCS. |
| **xarray** | Data structure (bands, `x`/`y`) and rechunking. |
| **rioxarray** | `.rio` accessor: writes CRS/nodata and the GeoTIFF (`to_raster`). |
| **dask[distributed]** | Parallelism and lazy chunks. With `--workers N` it starts a `LocalCluster` (threads, `processes=False`) with a dashboard. |
| **pyproj** | Transforms the bbox to the export CRS and snaps it to the pixel grid. |
| **python-dotenv** | Reads the `.env` file with the key path. |
| **typer** | Command-line interface. |

## Installation

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .          # installs the `gee-dl` command
# or: pip install -r requirements.txt  and run  python -m gee_dl ...
```

## Configuration

Copy `.env.example` to `.env` and point it to your service-account JSON key:

```
GEE_KEY_FILE=./secrets/key.json
# optional (default to values inside the JSON: client_email / project_id)
# GEE_SERVICE_ACCOUNT=my-sa@my-project.iam.gserviceaccount.com
# GEE_PROJECT=my-project
```

The service account needs read access to the asset and must be registered for Earth Engine use.
**Never commit the key** (`.gitignore` already ignores `.env`, `secrets/` and `*.json`).

## Usage

### Commands

| Command | What it does |
|---|---|
| `gee-dl ls PARENT` | Lists child assets of a folder/collection. |
| `gee-dl info ASSET [-f key=value]` | Shows type, bands, CRS, scale and image count (collections). |
| `gee-dl download ASSET [options]` | Downloads an existing asset to GeoTIFF(s). |
| `gee-dl mosaic --year Y [options]` | Builds a Landsat TOA annual mosaic live and downloads it. |

### Examples

```bash
# explore
gee-dl ls projects/user-project/assets
gee-dl info projects/user-project/LANDSAT/BRAZIL/mosaics -f year=2023

# single region (bbox in EPSG:4326: MINX MINY MAXX MAXY)
gee-dl download projects/user-project/LANDSAT/BRAZIL/mosaics \
  -f year=2023 --bbox -54.56 -22.05 -53.63 -21.19 --dtype uint32 -o ./out

# one .tif per grid feature, using a 47768 m square around each centroid
gee-dl download <asset> -f year=2023 \
  --geojson GRID.geojson --id-field id --buffer 47768 --workers 4 -o ./out

# selected bands, 10 m, UTM
gee-dl download <asset> --bands red,nir --scale 10 --crs EPSG:32722 --bbox ...
```

### `download` options

| Option | Description |
|---|---|
| `--out, -o` | Output folder (default `./downloads`). |
| `--bbox MINX MINY MAXX MAXY` | Region in EPSG:4326. |
| `--geojson` / `--id-field` | One region (one file) per feature; `--id-field` sets the filename suffix. |
| `--buffer` | Meters: replaces each region with a square centered on its centroid. |
| `--filter, -f key=value` | Property filter for collections (repeatable), e.g. `-f year=2023`. |
| `--bands` | Comma-separated band names. |
| `--scale` / `--crs` | Output resolution (m) and CRS (default: the asset's native values). |
| `--dtype` | `auto`, `uint8`, `uint16`, `uint32`, `int16`, `int32`, `float32`. |
| `--nodata` | Value used to fill masked pixels. |
| `--name` | Filename prefix (default derived from the asset and filters). |
| `--chunk` | Chunk size in pixels (default 512). |
| `--retries` | Attempts per region (default 3). |
| `--workers` | Local Dask workers (0 = default scheduler). |
| `--tile-px` | Split each region into N x N pixel tiles aligned to the pixel grid (e.g. `4096`). |
| `--overwrite` | Re-download even if the file already exists. |

Files are written as `{prefix}_{region_id}.tif`. Regions already downloaded are skipped, and writes are
atomic (`.partial` → final name), so an interrupted download never leaves a corrupt file under a valid name.
If any region fails, the CLI lists the failures at the end and exits with code 1.

## Live Landsat mosaic

`gee-dl mosaic` ports `AnnualMosaicCreator.get_mosaic_landsat`: it builds the annual median composite on the
fly for the area you give it and downloads the result. Nothing is created as a GEE asset.

Processing, per region/tile:

1. Scenes: Landsat TOA Collection 2 T1, filtered by date and by the region being exported.
   Sensors: L5 + L7 + L8 if `year < 2014`, otherwise L8 + L9 (same rule as the original).
2. Spectral indices (`NDVI`, `MNDWI`, `NDSI`, `NDWI`, `MMRI`) are computed per scene, same formulas as before.
3. Cloud mask from `QA_PIXEL`: dilated cloud (bit 1), cloud (bit 3), cloud shadow (bit 4).
4. Per-pixel median.
5. Bands are scaled by 255 and indices by `(v + 1) * 127`, then cast to uint8.

Defaults mirror `run.sh`: bands `blue,green,red,nir,swir1` (without `blue` before 2024), indices `NDVI,MNDWI`,
EPSG:4326 at 30 m. Masked pixels are written as `0` (tagged as nodata); change with `--nodata`.

```bash
# small area
gee-dl mosaic --year 2024 --bbox -54.56 -22.05 -53.63 -21.19 -o ./out

# whole country: approximate Brazil bbox split into 4096x4096 px tiles (~123 km at 30 m)
gee-dl mosaic --year 2024 --bbox -74.0 -33.8 -34.8 5.3 --tile-px 4096 --workers 4 -o ./brazil_2024

# grid workflow as before: one 47768 m square per grid cell
gee-dl mosaic --year 2024 --geojson GRID.geojson --id-field id --buffer 47768 -o ./out

# biennial composite (2023-2024) with custom bands and indices
gee-dl mosaic --year 2023 --span 2 --bands green,red,nir,swir1 --indices NDVI,MNDWI,NDWI --bbox ...
```

`mosaic` options (the common ones from `download` also apply: `--out`, `--bbox`, `--geojson`, `--id-field`,
`--buffer`, `--tile-px`, `--scale`, `--crs`, `--dtype`, `--nodata`, `--name`, `--chunk`, `--retries`,
`--workers`, `--overwrite`):

| Option | Description |
|---|---|
| `--year, -y` | Start year of the composite window (required). |
| `--span` | Number of years in the window (`2` = biennial). Default 1. |
| `--bands` | Any of `blue,green,red,nir,swir1,swir2`. |
| `--indices` | Any of `NDVI,MNDWI,NDSI,NDWI,MMRI`; `''` for none. |

**Large areas:** a country at 30 m is billions of pixels, so always pass `--tile-px`. Tiles share exact edges on a
common pixel grid (anchored at 0,0), so they can be merged with `gdal_merge.py` or a VRT without gaps or overlaps.
Tiles with no Landsat scenes are skipped. Tiles over the ocean or outside the country are still downloaded
(filled with nodata); use a country `--geojson` plus `--buffer`/your own grid if you want to avoid them.

## Notes

- **MapBiomas Landsat** is stored positive values only: use `--dtype uint32`.
- Without `--bbox`/`--geojson`, the CLI uses the asset's full footprint (can be very large).
- In projected CRS, xee names dimensions `X`/`Y`; in EPSG:4326 it uses `lon`/`lat`. The CLI handles both.
- The bbox is snapped to the pixel grid to avoid sub-pixel shifts between neighboring patches.
- GEE quotas apply: the high-volume endpoint is used by default, but many concurrent downloads may still be throttled.

## Project layout

```
gee_dl/
  config.py     # .env
  auth.py       # ee.Initialize with service account
  assets.py     # Image/ImageCollection, filters, projection
  geometry.py   # bbox, GeoJSON, buffer, pixel-aligned tiling, snap
  mosaic.py     # live Landsat TOA mosaic (port of create_mosaic.py)
  download.py   # xee -> xarray -> GeoTIFF
  cli.py        # ls / info / download / mosaic
```