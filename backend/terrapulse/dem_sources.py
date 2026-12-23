"""Copernicus GLO-30 discovery (public STAC, no login) and alignment to a GEM-15 source grid."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import threading
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import _projenv
_projenv.sanitize()

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.warp import Resampling, reproject, transform_bounds
from rasterio.windows import from_bounds

from .terrain_source import TerrainSourceError

COPERNICUS_DATASET = "Copernicus GLO-30 DSM"
COPERNICUS_COLLECTION = "cop-dem-glo-30"
COPERNICUS_STAC_API = "https://earth-search.aws.element84.com/v1"
COPERNICUS_VERTICAL_DATUM = "EGM2008 (EPSG:3855)"
COPERNICUS_LICENSE = "Copernicus DEM licence (free and open)"
COPERNICUS_ATTRIBUTION = "Produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA"


@dataclass(frozen=True)
class CopernicusItem:
    item_id: str
    href: str
    bounds: tuple[float, float, float, float]
    updated: str


def _https(href: str, region: str) -> str:
    """The bucket is public: read its objects over HTTPS rather than signed S3 requests."""
    if href.startswith("s3://"):
        bucket, _, key = href[5:].partition("/")
        return f"https://{bucket}.s3.{region}.amazonaws.com/{key}"
    if not href.startswith("https://"):
        raise TerrainSourceError(f"Copernicus GLO-30 asset is not an HTTPS or S3 URL: {href}")
    return href


class CopernicusCatalog:
    """Look up GLO-30 1-degree tiles through Element 84 Earth Search. Results are cached per process."""

    _cache: dict[tuple, list[CopernicusItem]] = {}
    _lock = threading.Lock()

    def __init__(self, api_url: str = COPERNICUS_STAC_API, timeout_seconds: float = 30):
        self.api_url = api_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def items_for_bounds(self, bounds: tuple[float, float, float, float]) -> list[CopernicusItem]:
        west, south, east, north = bounds
        if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
            raise TerrainSourceError("Bounds are invalid for a Copernicus GLO-30 lookup")
        # Round outwards to whole degrees (the tile size) so nearby blocks share one cached search.
        key = (self.api_url, math.floor(west), math.floor(south), math.ceil(east), math.ceil(north))
        with self._lock:
            cached = self._cache.get(key)
        items = cached if cached is not None else self._search(key)
        return [item for item in items if item.bounds[0] < east and item.bounds[2] > west
                and item.bounds[1] < north and item.bounds[3] > south]

    def _search(self, key: tuple) -> list[CopernicusItem]:
        query = urlencode({"collections": COPERNICUS_COLLECTION, "bbox": ",".join(map(str, key[1:])), "limit": 100})
        url = f"{self.api_url}/search?{query}"
        items = []
        for _ in range(20):   # follow paging links; a 1-degree-rounded block query needs one page
            document = self._fetch(url)
            for feature in document.get("features", []):
                try:
                    asset = feature["assets"]["data"]
                    region = feature.get("properties", {}).get("storage:region", "eu-central-1")
                    items.append(CopernicusItem(
                        feature["id"], _https(asset["href"], region),
                        tuple(float(v) for v in feature["bbox"]),
                        str(feature.get("properties", {}).get("updated") or feature["properties"]["datetime"]),
                    ))
                except (KeyError, TypeError, ValueError) as exc:
                    raise TerrainSourceError("Copernicus GLO-30 STAC item is missing its data asset") from exc
            url = next((link["href"] for link in document.get("links", []) if link.get("rel") == "next"), None)
            if not url:
                break
        items = sorted({item.item_id: item for item in items}.values(), key=lambda item: item.item_id)
        with self._lock:
            self._cache[key] = items
        return items

    def _fetch(self, url: str) -> dict:
        last = None
        for attempt in range(3):
            try:
                request = Request(url, headers={"Accept": "application/geo+json, application/json"})
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    document = json.loads(response.read())
                if isinstance(document, dict):
                    return document
                last = TypeError("not a JSON object")
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last = exc
            time.sleep(0.5 * (2 ** attempt))
        raise TerrainSourceError(f"Could not search the Copernicus GLO-30 STAC catalogue: {last}") from last


def read_copernicus_on_grid(items: list[CopernicusItem], crs, transform, shape: tuple[int, int]) -> np.ndarray:
    """Bilinearly resample GLO-30 tiles onto a GEM-15 window grid. Pixels no tile covers are NaN
    (Earth Search has no tiles over open sea)."""
    height, width = shape
    out = np.full(shape, np.nan, dtype=np.float32)
    if not items:
        return out
    left, top = transform.c, transform.f
    right, bottom = left + transform.a * width, top + transform.e * height
    geographic = transform_bounds(crs, "EPSG:4326", left, bottom, right, top, densify_pts=21)
    for item in items:
        for attempt in range(3):
            try:
                path = "/vsicurl/" + item.href if item.href.startswith("https://") else item.href
                with rasterio.open(path) as source:
                    margin = 3 * abs(source.transform.a)   # bilinear needs neighbours past the edge
                    window = from_bounds(geographic[0] - margin, geographic[1] - margin,
                                         geographic[2] + margin, geographic[3] + margin, source.transform)
                    col0, row0 = max(0, math.floor(window.col_off)), max(0, math.floor(window.row_off))
                    col1 = min(source.width, math.ceil(window.col_off + window.width))
                    row1 = min(source.height, math.ceil(window.row_off + window.height))
                    if col1 <= col0 or row1 <= row0:
                        values = None
                        break
                    window = rasterio.windows.Window(col0, row0, col1 - col0, row1 - row0)
                    values = source.read(1, window=window).astype(np.float32)
                    if source.nodata is not None and math.isfinite(source.nodata):
                        values[values == source.nodata] = np.nan
                    src_transform = source.window_transform(window)
                    src_crs = source.crs
                break
            except RasterioError as exc:
                if attempt == 2:
                    raise TerrainSourceError(f"Could not read Copernicus GLO-30 tile {item.item_id}: {exc}") from exc
                time.sleep(0.5 * (2 ** attempt))
        if values is None or values.size == 0:
            continue
        warped = np.full(shape, np.nan, dtype=np.float32)
        reproject(source=values, destination=warped, src_transform=src_transform, src_crs=src_crs,
                  src_nodata=np.nan, dst_transform=transform, dst_crs=crs, dst_nodata=np.nan,
                  resampling=Resampling.bilinear, init_dest_nodata=True)
        fill = ~np.isfinite(out) & np.isfinite(warped)
        out[fill] = warped[fill]
    return out
