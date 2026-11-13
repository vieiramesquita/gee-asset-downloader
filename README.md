# gee-dl

Python CLI that **downloads assets that already exist in Google Earth Engine (GEE)** as GeoTIFFs (LZW-compressed, tiled).
It does not build mosaics: it only reads an existing `Image` or `ImageCollection` and exports it region by region.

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
| `gee-dl download ASSET [options]` | Downloads the asset to GeoTIFF(s). |

### Examples

```bash
# explore
gee-dl ls projects/mapbiomas-mosaics/assets
gee-dl info projects/nexgenmap/MapBiomas2/LANDSAT/BRAZIL/mosaics-2 -f year=2023

# single region (bbox in EPSG:4326: MINX MINY MAXX MAXY)
gee-dl download projects/nexgenmap/MapBiomas2/LANDSAT/BRAZIL/mosaics-2 \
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
| `--overwrite` | Re-download even if the file already exists. |

Files are written as `{prefix}_{region_id}.tif`. Regions already downloaded are skipped, and writes are
atomic (`.partial` → final name), so an interrupted download never leaves a corrupt file under a valid name.
If any region fails, the CLI lists the failures at the end and exits with code 1.

## Notes

- **MapBiomas Landsat** is stored as int32 with positive values only: use `--dtype uint32`.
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
  geometry.py   # bbox, GeoJSON, buffer, snap
  download.py   # xee -> xarray -> GeoTIFF
  cli.py        # ls / info / download
```