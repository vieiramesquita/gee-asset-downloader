"""Live Landsat TOA annual mosaic.

Port of AnnualMosaicCreator.get_landsat / bqa_function / create_indices / get_mosaic_landsat.
Differences from the original:
  * filterBounds uses the region being exported, not a fixed South-America polygon
    (the median is per pixel, so the result is the same where scenes exist);
  * bands are selected by explicit names instead of mixed indices;
  * the unused `val` variable of bqa_function was dropped.
"""
from __future__ import annotations

from typing import List, Optional, Sequence

import ee

BANDS = ["blue", "green", "red", "nir", "swir1", "swir2"]
INDICES = ["NDVI", "MNDWI", "NDSI", "NDWI", "MMRI"]
DEFAULT_INDICES = ["NDVI", "MNDWI"]

_QA = "QA_PIXEL"
_TM_ETM = ["B1", "B2", "B3", "B4", "B5", "B7", _QA]   # Landsat 5 / 7
_OLI = ["B2", "B3", "B4", "B5", "B6", "B7", _QA]      # Landsat 8 / 9
_RENAMED = BANDS + ["BQA"]

_SENSORS = {
    "L5": ("LANDSAT/LT05/C02/T1_TOA", _TM_ETM),
    "L7": ("LANDSAT/LE07/C02/T1_TOA", _TM_ETM),
    "L8": ("LANDSAT/LC08/C02/T1_TOA", _OLI),
    "L9": ("LANDSAT/LC09/C02/T1_TOA", _OLI),
}


def default_bands(year: int) -> List[str]:
    """Same rule as run.sh: blue is only included from 2024 on."""
    if int(year) < 2024:
        return ["green", "red", "nir", "swir1"]
    return ["blue", "green", "red", "nir", "swir1"]


def sensors_for_year(year: int) -> List[str]:
    # same rule as the original get_landsat
    return ["L5", "L7", "L8"] if int(year) < 2014 else ["L8", "L9"]


def parse_names(text: str, allowed: Sequence[str], what: str) -> List[str]:
    names = [s.strip() for s in text.split(",") if s.strip()]
    bad = [n for n in names if n not in allowed]
    if bad:
        raise ValueError(f"{what} inválido(s): {', '.join(bad)}. Opções: {', '.join(allowed)}")
    return names


def landsat_collection(region: ee.Geometry, start: str, end: str, year: int) -> ee.ImageCollection:
    col: Optional[ee.ImageCollection] = None
    for sensor in sensors_for_year(year):
        asset, src_bands = _SENSORS[sensor]
        part = (ee.ImageCollection(asset)
                .filterDate(start, end)
                .filterBounds(region)
                .select(src_bands, _RENAMED))
        col = part if col is None else col.merge(part)
    return col


def mask_clouds(image: ee.Image) -> ee.Image:
    """QA_PIXEL bits: 1 = dilated cloud, 3 = cloud, 4 = cloud shadow."""
    qa = image.select("BQA")
    bad = qa.bitwiseAnd(1 << 1).Or(qa.bitwiseAnd(1 << 3)).Or(qa.bitwiseAnd(1 << 4))
    return image.updateMask(bad.Not())


def add_indices(image: ee.Image) -> ee.Image:
    ndvi = image.normalizedDifference(["nir", "red"]).rename("NDVI")
    mndwi = image.normalizedDifference(["green", "swir1"]).rename("MNDWI")
    ndsi = image.normalizedDifference(["swir1", "nir"]).rename("NDSI")  # as in the original formula
    ndwi = image.normalizedDifference(["green", "nir"]).rename("NDWI")
    mmri = (mndwi.abs().subtract(ndvi.abs())
            .divide(mndwi.abs().add(ndvi.abs())).rename("MMRI"))
    return image.addBands([ndvi, mndwi, ndsi, ndwi, mmri])


def build_mosaic(col: ee.ImageCollection, bands: Sequence[str], indices: Sequence[str]) -> ee.Image:
    """Median composite -> bands*255, indices (v+1)*127 -> uint8."""
    stable = col.map(add_indices).map(mask_clouds).median()
    out = stable.select(list(bands)).multiply(255)
    if indices:
        out = out.addBands(stable.select(list(indices)).add(1).multiply(127))
    return out.toByte()
