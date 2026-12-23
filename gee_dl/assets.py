from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple, Union

import ee


class AssetError(RuntimeError):
    pass


@dataclass
class LoadedAsset:
    image: ee.Image
    ref_projection: ee.Projection  # native projection of an asset image (not the one from mosaic())
    kind: str
    band_names: List[str]


def _coerce(value: str) -> Union[int, float, str]:
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


def parse_filters(items: Optional[Sequence[str]]) -> List[Tuple[str, Union[int, float, str]]]:
    out = []
    for item in items or []:
        if "=" not in item:
            raise AssetError(f"Invalid filter '{item}'. Use key=value (e.g. year=2023).")
        key, value = item.split("=", 1)
        out.append((key.strip(), _coerce(value.strip())))
    return out


def get_asset_type(asset_id: str) -> str:
    try:
        return ee.data.getAsset(asset_id)["type"]
    except Exception as exc:  # noqa: BLE001
        raise AssetError(f"Unable to access the asset '{asset_id}': {exc}") from exc


def load_asset(asset_id: str, filters=(), bands: Optional[Sequence[str]] = None) -> LoadedAsset:
    kind = get_asset_type(asset_id)

    if kind == "IMAGE":
        img = ee.Image(asset_id)
        ref_proj = img.select(0).projection()
    elif kind == "IMAGE_COLLECTION":
        col = ee.ImageCollection(asset_id)
        for key, value in filters:
            col = col.filter(ee.Filter.eq(key, value))
        first = col.first()
        ref_proj = first.select(0).projection()
        img = col.mosaic()
    else:
        raise AssetError(f"Asset type unsupported: {kind} (only IMAGE or IMAGE_COLLECTION).")

    if bands:
        band_list = list(bands)
        img = img.select(band_list)
    else:
        band_list = img.bandNames().getInfo()
    return LoadedAsset(image=img, ref_projection=ref_proj, kind=kind, band_names=band_list)


def resolve_projection(ref: ee.Projection, crs: Optional[str], scale: Optional[float]) -> ee.Projection:
    """Export projection. Without --crs/--scale, use the asset's native one."""
    base = ee.Projection(crs) if crs else ref
    if scale is None:
        scale = ref.nominalScale().getInfo()
    return base.atScale(scale)


def list_assets(parent: str) -> List[dict]:
    results, token = [], None
    while True:
        req = {"parent": parent}
        if token:
            req["pageToken"] = token
        resp = ee.data.listAssets(req)
        results.extend(resp.get("assets", []))
        token = resp.get("nextPageToken")
        if not token:
            return results
