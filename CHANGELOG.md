# Changelog

## [0.2.0] - 2026-12-22

### Added
- Native support for `xee >= 0.1.0` (`v0.1.2+`) using explicit pixel grid parameters (`crs`, `crs_transform`, `shape_2d`) and CF-standard `(time, y, x)` north-up orientation.
- New `--engine direct` backend (default) using `ee.data.computePixels` + `rasterio` with automatic sub-windowing under EE's 48 MB payload limit (~9× faster than legacy `xee 0.0.20` + Dask).
- Support for default OAuth / ADC authentication (`earthengine authenticate` + `--project` / `GEE_PROJECT`) alongside Service Account JSON (`GEE_KEY_FILE`).
- Concurrent tile downloading via `ThreadPoolExecutor` (`--workers`) with exponential backoff + jitter on `429`/quota errors.
- Automatic tile stitching (`--merge`) via GDAL (`gdalbuildvrt` + `gdal_translate`, with `rasterio.merge` fallback) and optional `--clean-tiles`.
- `--version` CLI flag and unit test suite (`tests/`).

### Fixed
- Missing imports (`infer_dtype`, `Callable` in `cli.py`; `BBox`, `Tuple` in `geometry.py`).
- `--out` path bug that unconditionally prefixed `./downloads/` (causing `./downloads/downloads`).
- Unused `aligned` flag and redundant `projection.getInfo()` / `snap_geometry().getInfo()` RPCs per tile.
- 1-pixel extra nodata row caused by legacy `xee 0.0.x` bounding-box rounding.
- Silent masking corruption on integer dtypes by unmasking with `nodata` server-side before casting.

## [0.1.0] - Upstream baseline
- Original `MariaLuize/gee-asset-downloader` implementation using `xee 0.0.x` and Dask `LocalCluster`.
