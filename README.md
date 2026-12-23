# Google Earth Engine Downloader CLI (`gee-dl`)

Fast, distributed Python CLI for downloading **Google Earth Engine (GEE) assets** and **live Landsat TOA annual mosaics** directly to LZW-compressed, tiled GeoTIFFs — without exporting through Google Drive or Google Cloud Storage (GCS).

> Forked and upgraded from [MariaLuize/gee-asset-downloader](https://github.com/MariaLuize/gee-asset-downloader) (`v0.2.0`).

## What's new in `v0.2.0`

- **Upgraded to `xee >= 0.1.0` (`v0.1.2+`):** uses explicit pixel grid parameters (`crs`, `crs_transform`, `shape_2d`) and CF-standard `(time, y, x)` north-up orientation — eliminating legacy `xee 0.0.x` API breakage, `.transpose()` hacks, and 1-pixel bounding-box rounding rows.
- **New `--engine direct` backend (default):** streams tiles directly via `ee.data.computePixels` + `rasterio` (with automatic sub-windowing under EE's 48 MB limit), avoiding per-tile Xee metadata RPCs and Dask cluster overhead while remaining **100% bit-for-bit identical** to `--engine xee`.
- **Up to 9× faster downloads:** concurrent tile execution via `ThreadPoolExecutor`, adaptive chunk sizing (`safe_chunk_size`), zero redundant `.getInfo()` calls per tile, and exponential backoff + jitter for GEE `429`/quota throttling.
- **Flexible authentication:** works with both **Service Account JSON** (`GEE_KEY_FILE`) and standard local **OAuth / ADC** (`earthengine authenticate` + `--project` / `GEE_PROJECT`).
- **Built-in tile stitching (`--merge`, `--clean-tiles`):** automatically mosaics downloaded tiles into a single tiled LZW GeoTIFF via `gdalbuildvrt` + `gdal_translate` (with `rasterio.merge` fallback).
- **Bug fixes from `v0.1.0`:** fixed missing `infer_dtype` / `Callable` / `BBox` / `Tuple` imports, fixed `--out` path duplication (`./downloads/downloads`), fixed unused `aligned` parameter, and proper server-side `.unmask(nodata)` before integer casting so `0` is never confused with masked pixels.

### Benchmark (1 full Landsat scene, `6160 × 6754 px`, 30 m `EPSG:4326`, 1-band `uint8`, `25.6 MB` LZW GeoTIFF)

| Engine | Configuration | Total time (download + merge) | Speedup | Pixel match |
|---|---|---:|---:|---|
| Legacy `gee-dl` (`xee==0.0.20`) | 4 tiles `4096px`, `chunk=512`, Dask `workers=4` | `91.5 s` | `1.0×` | 1 extra nodata row (`6161×6754`) |
| `gee-dl v0.2.0` (`--engine xee`, `xee==0.1.2`) | 16 tiles `2048px`, `chunk=2048`, `workers=8` | `22.7 s` | **`4.0×`** | 100.0% bit-exact (`6160×6754`) |
| `gee-dl v0.2.0` (`--engine direct`) | 16 tiles `2048px`, `chunk=2048`, `workers=8` | **`9.9 s`** | **`9.2×`** | 100.0% bit-exact (`6160×6754`) |

## Installation

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
# verify
gee-dl --version
```

## Authentication

Choose either mode:

**Option 1 — Local OAuth (quickest for interactive workstations):**
```bash
earthengine authenticate
export GEE_PROJECT=my-gee-project
# or pass --project my-gee-project on each command
```

**Option 2 — Service Account JSON (headless servers / CI):**
Copy `env.example` to `.env`:
```env
GEE_KEY_FILE=./secrets/key.json
# optional (defaults to client_email / project_id inside JSON)
# GEE_SERVICE_ACCOUNT=my-sa@my-project.iam.gserviceaccount.com
# GEE_PROJECT=my-project
```
Never commit `.env`, `secrets/`, or `*.json` keys.

## Usage

### Commands

| Command | Description |
|---|---|
| `gee-dl ls PARENT` | Lists child assets of a folder or collection. |
| `gee-dl info ASSET [-f key=value]` | Inspects type, bands, CRS, nominal scale, and image count. |
| `gee-dl download ASSET [options]` | Downloads an existing `Image` or `ImageCollection` to GeoTIFF(s). |
| `gee-dl mosaic --year Y [options]` | Builds a live Landsat TOA annual median mosaic and downloads it. |

### Examples

```bash
# Inspect an asset
gee-dl info projects/my-project/assets/my_raster --project my-gee-project

# Fast tiled download + automatic merge (direct computePixels engine, 8 threads)
gee-dl download projects/my-project/assets/my_raster \
  --project my-gee-project \
  --bbox -48.86 -16.73 -47.04 -15.07 \
  --tile-px 2048 --workers 8 --nodata 255 --dtype uint8 \
  --merge --clean-tiles -o ./out

# Same download using the Xee >= 0.1.0 engine explicitly
gee-dl download projects/my-project/assets/my_raster \
  --project my-gee-project \
  --bbox -48.86 -16.73 -47.04 -15.07 \
  --engine xee --tile-px 2048 --workers 8 -o ./out

# Download one GeoTIFF per GeoJSON feature (47768 m square around each centroid)
gee-dl download <asset> -f year=2023 \
  --geojson GRID.geojson --id-field id --buffer 47768 --workers 6 -o ./out

# Live Landsat TOA annual median mosaic
gee-dl mosaic --year 2024 --bbox -48.86 -16.73 -47.04 -15.07 \
  --tile-px 2048 --workers 4 --merge -o ./out_mosaic
```

### Key options (`download` & `mosaic`)

| Option | Default | Description |
|---|---|---|
| `--out, -o` | `./downloads` | Output directory. |
| `--project, -p` | `.env` | GEE Cloud project ID. |
| `--engine` | `direct` | Backend: `direct` (`ee.data.computePixels` + `rasterio`) or `xee` (`xee >= 0.1.0`). |
| `--bbox MINX MINY MAXX MAXY` | — | Region in `EPSG:4326`. |
| `--geojson` / `--id-field` | — | One region per feature; optional property for filename suffix. |
| `--buffer` | — | Replaces each region with an N-meter square centered on its centroid. |
| `--tile-px` | — | Splits each region into exact pixel-aligned `N × N` tiles anchored at `(0, 0)`. |
| `--chunk` | `2048` (`1024` for `mosaic`) | Max chunk size per request (auto-capped below GEE's 48 MB limit). |
| `--workers` | `4` | Concurrent download threads (4–8 recommended). |
| `--merge` / `--clean-tiles` | `False` | Stitch tiles into `{prefix}_merged.tif` and optionally delete tile files. |
| `--nodata` | `None` (`0.0` for `mosaic`) | Unmasked fill value written to GeoTIFF nodata tag. |
| `--dtype` | `auto` (`uint8` for `mosaic`) | `auto`, `uint8`, `uint16`, `uint32`, `int16`, `int32`, `float32`. |
| `--retries` | `4` | Retry attempts per tile with exponential backoff + jitter for `429`/`5xx`. |
| `--overwrite` | `False` | Re-download even if the output file already exists. |

## Notes on heavy Earth Engine graphs

Both `--engine direct` and `--engine xee` use GEE's interactive `computePixels` endpoint (5-minute timeout, 48 MB payload cap per call). For heavy multi-scene Random Forest or large-scale training workflows, materialize the classification first via `ee.batch.Export.image.toAsset` and then download the resulting asset with `gee-dl download`.

## License

Apache-2.0 / same terms as upstream [MariaLuize/gee-asset-downloader](https://github.com/MariaLuize/gee-asset-downloader).
