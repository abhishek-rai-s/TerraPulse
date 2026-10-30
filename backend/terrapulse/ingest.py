"""Sentinel-2 L2A ingestion: STAC discovery + windowed, aligned COG reads onto the regional grid.

Scale/offset are read from each asset's `raster:bands` metadata; if absent we REFUSE to guess (the offset changed at
processing baseline 04.00, so a wrong guess silently corrupts NDVI)."""
from __future__ import annotations
import datetime as dt, time
from dataclasses import dataclass, field
import numpy as np, rasterio
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from .core import ndvi, scl_valid_mask, apply_mask

EARTH_SEARCH = "https://earth-search.aws.element84.com/v1"
COLLECTION = "sentinel-2-l2a"

class IngestError(RuntimeError): pass
class AssetError(IngestError): pass


def read_aligned(href, grid, resampling=Resampling.nearest, retries=0, backoff=2.0):
    """Windowed read of one band reprojected onto `grid` (only needed COG blocks are fetched). -> (array, outside_footprint_mask)"""
    last = None
    for attempt in range(retries + 1):
        try:
            with rasterio.open(href) as src:
                nd = src.nodata
                with WarpedVRT(src, crs=grid.crs, transform=grid.transform, width=grid.width, height=grid.height,
                               resampling=resampling, nodata=nd, add_alpha=True, init_dest_nodata=False) as vrt:
                    data = vrt.read(1); alpha = vrt.read(vrt.count)
            return data, alpha == 0
        except rasterio.errors.RasterioIOError as e:
            last = e; time.sleep(backoff * (attempt + 1)) if attempt < retries else None
    raise AssetError(f"cannot read asset {href}: {last}") from last


@dataclass
class SceneRef:
    id: str; datetime: dt.datetime; cloud: float | None
    red: str; nir: str; scl: str; scale: float; offset: float
    baseline: str | None = None
    extra: dict = field(default_factory=dict)


def _scale_offset(asset, name):
    rb = (asset.extra_fields or {}).get("raster:bands")
    if not rb or "scale" not in rb[0] or "offset" not in rb[0]:
        raise AssetError(f"asset '{name}' has no raster:bands scale/offset; refusing to guess")
    return float(rb[0]["scale"]), float(rb[0]["offset"])


def scene_from_item(item, assets=("red", "nir", "scl")) -> SceneRef:
    a = item.assets; kr, kn, ks = assets
    for k in assets:
        if k not in a: raise AssetError(f"item {item.id} lacks asset '{k}'")
    sc_r, off_r = _scale_offset(a[kr], kr); sc_n, off_n = _scale_offset(a[kn], kn)
    if (sc_r, off_r) != (sc_n, off_n):
        raise AssetError(f"item {item.id}: red/nir scale/offset differ")
    return SceneRef(item.id, item.datetime, item.properties.get("eo:cloud_cover"),
                    a[kr].href, a[kn].href, a[ks].href, sc_r, off_r,
                    item.properties.get("s2:processing_baseline"))


def discover(bbox_wgs84, start: dt.date, end: dt.date, client=None, max_cloud=80.0,
             stac_url=EARTH_SEARCH, collection=COLLECTION, assets=("red", "nir", "scl")):
    """Return (scenes, skipped[{id,reason}]) deduplicated by item id."""
    if client is None:
        from pystac_client import Client
        client = Client.open(stac_url)
    search = client.search(collections=[collection], bbox=list(bbox_wgs84),
                           datetime=f"{start.isoformat()}/{end.isoformat()}",
                           query={"eo:cloud_cover": {"lt": max_cloud}}, max_items=5000)
    scenes, skipped, seen = [], [], set()
    for it in search.items():
        if it.id in seen: continue
        seen.add(it.id)
        try: scenes.append(scene_from_item(it, assets))
        except AssetError as e: skipped.append({"id": it.id, "reason": str(e)})
    scenes.sort(key=lambda s: s.datetime)
    return scenes, skipped


def scene_ndvi(sc: SceneRef, grid, valid_classes=(4, 5, 6), retries=0):
    """Masked NDVI on `grid` + (footprint_fraction, valid_fraction)."""
    red, out_r = read_aligned(sc.red, grid, retries=retries); nir, out_n = read_aligned(sc.nir, grid, retries=retries)
    scl, out_s = read_aligned(sc.scl, grid, retries=retries)         # nearest; 20 m -> grid
    footprint = ~(out_r | out_n | out_s)
    v = ndvi(red, nir, scale=sc.scale, offset=sc.offset, red_nodata=0, nir_nodata=0)
    v = apply_mask(v, scl_valid_mask(scl, valid_classes) & footprint)
    return v, float(footprint.mean()), float(np.isfinite(v).mean())


def read_day(scenes, grid, valid_classes, gdal_opts=None, retries=0):
    """All scenes of one acquisition date, mosaicked (first valid pixel wins) so overlapping tiles
    are not double counted. -> (ndvi or None, [log entries])"""
    out, log = None, []
    with rasterio.Env(**(gdal_opts or {})):
        for sc in scenes:
            try: v, fp, vf = scene_ndvi(sc, grid, valid_classes, retries)
            except AssetError as e: log.append({"id": sc.id, "status": "failed", "reason": str(e)}); continue
            if fp <= 0: log.append({"id": sc.id, "status": "no_coverage"}); continue
            log.append({"id": sc.id, "date": sc.datetime.date().isoformat(), "status": "all_invalid" if vf == 0 else "ok",
                        "footprint": round(fp, 4), "valid_fraction": round(vf, 4), "baseline": sc.baseline})
            out = v if out is None else np.where(np.isnan(out), v, out).astype(np.float32)
    return out, log
