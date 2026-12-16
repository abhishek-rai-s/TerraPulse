"""
Fast vegetation / crop intensity on the fixed national 10 m grid (EPSG:7755).

Design
------
* Cells are the app's existing 1 x 1 km cells on the fixed national 10 m grid
  (EPSG:7755): 100 x 100 px each. An AOI just selects cells; a slightly
  different AOI reuses every cell already stored and fetches only new ones.

* Per cell and year the method needs one compact layer (uint8, 36 bands):
      mx01..mx12  monthly max NDVI, encoded round((NDVI + 1) * 100), 255 = no data
      nv01..nv12  valid observations in the month (one per day; capped at 254)
      na01..na12  observations with NDVI > 0.40 in the month (capped at 254)
  These are the existing monthly cache's max_ndvi / n_valid / n_above, so
  cells/years already in that cache are converted locally through
  `legacy_loader` - no download.

* Only cells/years found in neither cache are fetched from Earth Engine with
  ee.data.computePixels, in blocks of fetch_block x fetch_block cells (one
  request per block per year, parallel, no Export tasks). Every cell of a
  fetched block is stored, so nearby AOI changes are usually free.

* Classification, AOI masking (pixel-centre rule), area tables and maps run
  locally with numpy. Thresholds and seasons can change without re-download.

Rules - ONE test, applied to a month and to a season
-----
  For a period (a month, or a season = its months combined):
      max      highest monthly max NDVI     n   total valid observations
      above    total observations with NDVI > 0.40

      vegetated  = n >= 2 AND max > 0.45 AND above >= 2
                   OR  n == 1 AND max > 0.45
      not veg.   = n >= 1 and not vegetated
      no data    = n == 0

  Annual = number of vegetated seasons (0-4); no data if no season has data.
  Evergreen vegetation passes every season (it is above 0.40 all the time),
  so it scores 4 without any special rule. A single bright observation among
  several is NOT enough - that is what removes the spurious extra area.

Usage
-----
    import ee
    ee.Initialize(project="your-cloud-project")
    from intensity.engine import Config, run_aoi
    cfg = Config(cache_dir="cache")
    run_aoi("aoi.geojson", 2017, 2025, cfg, out_dir="out")

Used through intensity.service (TerraPulse integration).
"""

from __future__ import annotations

import csv
import json
import math
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
from pyproj import CRS, Proj, Transformer
from rasterio.features import geometry_mask
from rasterio.transform import Affine
from shapely.geometry import box, shape, mapping
from shapely.ops import transform as shp_transform

Tile = Tuple[int, int]

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
NODATA_U8 = 255
# GeoTIFF codes
TIF_NO_DATA, TIF_NOT_CROP, TIF_OUTSIDE = 253, 254, 255


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
@dataclass
class Config:
    cache_dir: str = "cache"

    # Fixed national grid (match settings.toml)
    grid_crs: str = "EPSG:7755"
    pixel: float = 10.0
    origin_x: float = 0.0
    origin_y: float = 0.0
    tile_px: int = 100                  # one cell = 100 x 100 px = 1 km
    fetch_block: int = 10               # fetch 10 x 10 cells per EE request

    # Fetch-time settings (changing these starts a new cache folder)
    max_cloud_pct: int = 60
    valid_scl: Tuple[int, ...] = (4, 5, 6)
    lulc_asset: str = "projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS"
    crops_class: int = 5
    n_above_ndvi: float = 0.40          # threshold behind n_above (fixed at fetch)

    # Local rule settings (change freely, no re-download)
    green_ndvi: float = 0.45            # max NDVI must exceed this
    min_above: int = 2                  # observations > n_above_ndvi needed (n >= 2)
    seasons: List[Tuple[str, List[int]]] = field(default_factory=lambda: [
        ("winter", [1, 2]),
        ("summer", [3, 4, 5]),
        ("monsoon", [6, 7, 8, 9]),
        ("post_monsoon", [10, 11, 12]),
    ])

    # Areas: True = correct grid-cell area to true ground area with the
    # projection's areal scale factor (EPSG:7755 is conformal, not equal-area)
    true_area: bool = True

    # Fetching
    workers: int = 8
    retries: int = 5

    @property
    def tile_m(self) -> float:
        return self.tile_px * self.pixel

    @property
    def ndvi_dir(self) -> str:
        sig = "c{}_s{}_a{}_v3".format(self.max_cloud_pct,
                                      "".join(str(s) for s in self.valid_scl),
                                      int(round(self.n_above_ndvi * 100)))
        return os.path.join(self.cache_dir, "ndvi_" + sig)

    @property
    def crop_dir(self) -> str:
        return os.path.join(self.cache_dir, "crop_c{}".format(self.crops_class))


# ---------------------------------------------------------------------------
# Grid / tiles
# ---------------------------------------------------------------------------
def tile_bounds(t: Tile, cfg: Config) -> Tuple[float, float, float, float]:
    tx, ty = t
    left = cfg.origin_x + tx * cfg.tile_m
    bottom = cfg.origin_y + ty * cfg.tile_m
    return left, bottom, left + cfg.tile_m, bottom + cfg.tile_m


def tile_transform(t: Tile, cfg: Config) -> Affine:
    left, _, _, top = tile_bounds(t, cfg)
    return Affine(cfg.pixel, 0.0, left, 0.0, -cfg.pixel, top)


def aoi_to_grid(aoi_geojson, cfg: Config):
    """GeoJSON (WGS84) geometry / feature / collection or path -> shapely in grid CRS."""
    if isinstance(aoi_geojson, str):
        with open(aoi_geojson) as f:
            aoi_geojson = json.load(f)
    gj = aoi_geojson
    if gj.get("type") == "FeatureCollection":
        from shapely.ops import unary_union
        geom = unary_union([shape(f["geometry"]) for f in gj["features"]])
    elif gj.get("type") == "Feature":
        geom = shape(gj["geometry"])
    else:
        geom = shape(gj)
    tr = Transformer.from_crs("EPSG:4326", cfg.grid_crs, always_xy=True)
    return shp_transform(tr.transform, geom)


def tiles_for(aoi_grid, cfg: Config) -> List[Tile]:
    minx, miny, maxx, maxy = aoi_grid.bounds
    tx0 = math.floor((minx - cfg.origin_x) / cfg.tile_m)
    tx1 = math.floor((maxx - cfg.origin_x) / cfg.tile_m)
    ty0 = math.floor((miny - cfg.origin_y) / cfg.tile_m)
    ty1 = math.floor((maxy - cfg.origin_y) / cfg.tile_m)
    out = []
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            if aoi_grid.intersects(box(*tile_bounds((tx, ty), cfg))):
                out.append((tx, ty))
    return out


def aoi_pixel_mask(aoi_grid, t: Tile, cfg: Config) -> np.ndarray:
    """True where the pixel centre is inside the AOI."""
    return geometry_mask([mapping(aoi_grid)], out_shape=(cfg.tile_px, cfg.tile_px),
                         transform=tile_transform(t, cfg), invert=True,
                         all_touched=False)


def pixel_area_ha(t: Tile, cfg: Config) -> float:
    """Area of one pixel in this tile, in hectares."""
    a = cfg.pixel * cfg.pixel / 1e4
    if not cfg.true_area:
        return a
    left, bottom, right, top = tile_bounds(t, cfg)
    tr = Transformer.from_crs(cfg.grid_crs, "EPSG:4326", always_xy=True)
    lon, lat = tr.transform((left + right) / 2, (bottom + top) / 2)
    k = Proj(CRS(cfg.grid_crs)).get_factors(lon, lat).areal_scale
    return a / k


# ---------------------------------------------------------------------------
# Earth Engine side (compact layers, fetched per tile)
# ---------------------------------------------------------------------------
def _ee():
    import ee  # imported lazily so local-only use needs no EE install
    return ee


def _ee_region(b: Tile, cfg: Config):
    ee = _ee()
    return ee.Geometry.Rectangle(list(block_bounds(b, cfg)), cfg.grid_crs, False)


def ee_year_image(year: int, region, cfg: Config):
    """36-band uint8 image: mx01..12 monthly max NDVI, nv01..12 valid days,
    na01..12 days with NDVI > n_above_ndvi. Same-day images are mosaicked first,
    so counts are per day (as in the original pipeline)."""
    ee = _ee()
    scl = list(cfg.valid_scl)
    s2 = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
          .filterBounds(region)
          .filterDate("{}-01-01".format(year), "{}-01-01".format(year + 1))
          .filter(ee.Filter.lte("CLOUDY_PIXEL_PERCENTAGE", cfg.max_cloud_pct))
          .select(["B4", "B8", "SCL"]))

    def prep(img):
        ok = img.select("SCL").remap(scl, [1] * len(scl), 0)
        ndvi = img.normalizedDifference(["B8", "B4"]).rename("ndvi")
        d = ee.Date(img.get("system:time_start"))
        return (ndvi.updateMask(ok)
                .updateMask(ndvi.gte(-1).And(ndvi.lte(1)))
                .toFloat()
                .set({"system:time_start": img.get("system:time_start"),
                      "src_id": img.get("system:index"),
                      "date": d.format("YYYY-MM-dd"),
                      "month": d.get("month")}))

    col = s2.map(prep)
    # one image per day: same-day images in a fixed order, first valid value kept
    days = col.distinct("date")
    joined = ee.Join.saveAll(matchesKey="imgs", ordering="src_id").apply(
        days, col, ee.Filter.equals(leftField="date", rightField="date"))
    daily = ee.ImageCollection(joined.map(
        lambda f: ee.ImageCollection.fromImages(ee.List(f.get("imgs")))
        .reduce(ee.Reducer.firstNonNull()).rename("ndvi").toFloat()
        .set({"system:time_start": f.get("system:time_start"), "month": f.get("month")})))
    empty = ee.ImageCollection([
        ee.Image.constant(0).toFloat().rename("ndvi").updateMask(ee.Image(0))])

    def enc(img):
        return img.add(1).multiply(100).round().unmask(NODATA_U8).toUint8()

    mx, nv, na = [], [], []
    for m in range(1, 13):
        sub = daily.filter(ee.Filter.eq("month", m)).merge(empty)
        mx.append(enc(sub.max()).rename("mx{:02d}".format(m)))
        nv.append(sub.count().unmask(0).min(254).toUint8().rename("nv{:02d}".format(m)))
        na.append(sub.map(lambda i: i.gt(cfg.n_above_ndvi)).sum().unmask(0)
                  .min(254).toUint8().rename("na{:02d}".format(m)))
    return ee.Image.cat(mx + nv + na)


def ee_crop_image(lulc_year: int, region, cfg: Config):
    ee = _ee()
    start = ee.Date.fromYMD(lulc_year, 1, 1)
    return (ee.ImageCollection(cfg.lulc_asset).filterBounds(region)
            .filterDate(start, start.advance(1, "year")).mosaic()
            .select(0).eq(cfg.crops_class).unmask(0).toUint8().rename("crop"))


def block_bounds(b: Tile, cfg: Config):
    size = cfg.tile_m * cfg.fetch_block
    left = cfg.origin_x + b[0] * size
    bottom = cfg.origin_y + b[1] * size
    return left, bottom, left + size, bottom + size


def block_of(t: Tile, cfg: Config) -> Tile:
    return t[0] // cfg.fetch_block, t[1] // cfg.fetch_block


def cells_of_block(b: Tile, cfg: Config) -> List[Tile]:
    n = cfg.fetch_block
    return [(b[0] * n + i, b[1] * n + j) for i in range(n) for j in range(n)]


def compute_block(image, b: Tile, cfg: Config) -> np.ndarray:
    """Fetch one block of `image` on the fixed grid -> (bands, H, W) uint8."""
    ee = _ee()
    left, _, _, top = block_bounds(b, cfg)
    npx = cfg.tile_px * cfg.fetch_block
    req = {
        "expression": image,
        "fileFormat": "NUMPY_NDARRAY",
        "grid": {
            "dimensions": {"width": npx, "height": npx},
            "affineTransform": {"scaleX": cfg.pixel, "shearX": 0, "translateX": left,
                                "shearY": 0, "scaleY": -cfg.pixel, "translateY": top},
            "crsCode": cfg.grid_crs,
        },
    }
    delay = 2.0
    for attempt in range(cfg.retries):
        try:
            arr = ee.data.computePixels(req)
            return np.stack([np.asarray(arr[n], dtype=np.uint8) for n in arr.dtype.names])
        except Exception as e:  # quota / transient errors
            if attempt == cfg.retries - 1:
                raise
            msg = str(e).lower()
            if "too many" in msg or "quota" in msg or "429" in msg or "timed out" in msg or "503" in msg:
                time.sleep(delay)
                delay *= 2
            else:
                raise


_LULC_YEARS: Optional[List[int]] = None


def lulc_years(cfg: Config) -> List[int]:
    """Years available in the Esri LULC collection (cached on disk)."""
    global _LULC_YEARS
    if _LULC_YEARS is not None:
        return _LULC_YEARS
    path = os.path.join(cfg.cache_dir, "lulc_years.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 30 * 86400:
        with open(path) as f:
            _LULC_YEARS = json.load(f)
        return _LULC_YEARS
    ee = _ee()
    yrs = (ee.ImageCollection(cfg.lulc_asset).aggregate_array("system:time_start")
           .map(lambda t: ee.Date(t).get("year")).distinct().sort().getInfo())
    os.makedirs(cfg.cache_dir, exist_ok=True)
    with open(path, "w") as f:
        json.dump(yrs, f)
    _LULC_YEARS = yrs
    return yrs


def mask_year_for(year: int, cfg: Config) -> int:
    yrs = lulc_years(cfg)
    if year in yrs:
        return year
    if year > max(yrs):
        return max(yrs)
    if year < min(yrs):
        return min(yrs)
    return max(y for y in yrs if y <= year)


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def _path(kind_dir: str, year: int, t: Tile) -> str:
    return os.path.join(kind_dir, str(year), "{}_{}.npz".format(*t))


def _save(path: str, arr: np.ndarray):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.npz"
    np.savez_compressed(tmp, a=arr)
    os.replace(tmp, path)


def _load(path: str) -> np.ndarray:
    with np.load(path) as z:
        return z["a"]


# Existing-cache adapter --------------------------------------------------
# Set Config-independent hook: legacy_loader(year, cell, cfg) -> dict or None
#   dict keys (numpy, shape (12, tile_px, tile_px), row 0 = north edge):
#     "max_ndvi"  float, NaN where no data
#     "n_valid"   int, valid observations (days) in the month
#     "n_above"   int, observations with NDVI > 0.40 in the month
#   Return None if the cell/year is not in the existing cache.
legacy_loader = None


def from_monthly(max_ndvi, n_valid, n_above) -> np.ndarray:
    """Existing monthly cache arrays (12, H, W) -> compact 36-band uint8 layer."""
    mx = np.asarray(max_ndvi, dtype=np.float32)
    nv = np.nan_to_num(np.asarray(n_valid, dtype=np.float32), nan=0)
    na = np.nan_to_num(np.asarray(n_above, dtype=np.float32), nan=0)
    mx = np.where(nv > 0, mx, np.nan)                 # no observations -> no data
    enc = np.where(np.isfinite(mx), np.round((np.clip(mx, -1, 1) + 1) * 100), NODATA_U8)
    nv = np.where(np.isfinite(mx), np.clip(nv, 1, 254), 0)
    na = np.clip(np.minimum(na, nv), 0, 254)
    return np.concatenate([enc, nv, na]).astype(np.uint8)


def load_layer(year: int, t: Tile, cfg: Config) -> Optional[np.ndarray]:
    """Compact layer for a cell/year: own cache, else existing cache, else None."""
    p = _path(cfg.ndvi_dir, year, t)
    if os.path.exists(p):
        return _load(p)
    if legacy_loader is not None:
        d = legacy_loader(year, t, cfg)
        if d is not None:
            arr = from_monthly(d["max_ndvi"], d["n_valid"], d["n_above"])
            _save(p, arr)          # converted once, then read from the compact cache
            return arr
    return None


def _fetch_block(kind: str, year: int, b: Tile, cfg: Config):
    region = _ee_region(b, cfg)
    img = ee_year_image(year, region, cfg) if kind == "ndvi" else ee_crop_image(year, region, cfg)
    arr = compute_block(img, b, cfg)
    T = cfg.tile_px
    n = cfg.fetch_block
    for (cx, cy) in cells_of_block(b, cfg):
        i, j = cx - b[0] * n, cy - b[1] * n           # column, row-from-bottom
        r0 = (n - 1 - j) * T
        sub = arr[:, r0:r0 + T, i * T:(i + 1) * T]
        if kind == "ndvi":
            _save(_path(cfg.ndvi_dir, year, (cx, cy)), sub)
        else:
            _save(_path(cfg.crop_dir, year, (cx, cy)), sub[0])
    return kind, year, b


def ensure_cache(tiles: Iterable[Tile], years: Iterable[int], cfg: Config,
                 progress=print) -> Dict[str, int]:
    """Make sure every cell/year is available: compact cache, then existing
    cache (converted), then Earth Engine (by block)."""
    tiles = list(tiles)
    years = list(years)
    blocks = set()
    reused = 0
    for y in years:
        for t in tiles:
            if os.path.exists(_path(cfg.ndvi_dir, y, t)):
                continue
            if load_layer(y, t, cfg) is not None:
                reused += 1
                continue
            blocks.add(("ndvi", y, block_of(t, cfg)))
    for my in sorted({mask_year_for(y, cfg) for y in years}):
        for t in tiles:
            if not os.path.exists(_path(cfg.crop_dir, my, t)):
                blocks.add(("crop", my, block_of(t, cfg)))
    stats = {"reused_from_existing_cache": reused, "ee_requests": len(blocks)}
    if not blocks:
        return stats
    done = 0
    with ThreadPoolExecutor(max_workers=cfg.workers) as ex:
        futs = [ex.submit(_fetch_block, k, y, b, cfg) for k, y, b in sorted(blocks)]
        for f in as_completed(futs):
            f.result()
            done += 1
            if progress and (done % 10 == 0 or done == len(blocks)):
                progress("fetched {}/{} blocks".format(done, len(blocks)))
    return stats


# ---------------------------------------------------------------------------
# Local classification (numpy)
# ---------------------------------------------------------------------------
def classify(bands: np.ndarray, cfg: Config):
    """bands (36, H, W) uint8 -> dict of class arrays (uint8)."""
    thr = int(round((cfg.green_ndvi + 1) * 100))      # encoded threshold
    mx = bands[0:12]
    nv = bands[12:24].astype(np.int32)
    na = bands[24:36].astype(np.int32)

    def test(idx):
        """The single rule, on the months in idx combined."""
        n = nv[idx].sum(axis=0)
        above = na[idx].sum(axis=0)
        m = np.where(mx[idx] == NODATA_U8, 0, mx[idx]).max(axis=0)   # 0 < any valid code
        high = m > thr
        veg = ((n >= 2) & high & (above >= cfg.min_above)) | ((n == 1) & high)
        c = np.full(n.shape, 9, np.uint8)
        c[n > 0] = 0
        c[veg] = 1
        return c

    months = [test([i]) for i in range(12)]
    seasons = []
    veg_seasons = np.zeros(mx.shape[1:], np.uint8)
    valid_seasons = np.zeros(mx.shape[1:], np.uint8)
    for _, mlist in cfg.seasons:
        sc = test([x - 1 for x in mlist])
        seasons.append(sc)
        veg_seasons += (sc == 1)
        valid_seasons += (sc != 9)
    annual = veg_seasons.copy()
    annual[valid_seasons == 0] = 9
    return {"months": months, "seasons": seasons, "annual": annual}


# ---------------------------------------------------------------------------
# AOI report
# ---------------------------------------------------------------------------
PERIOD_CLASSES = [("vegetated", 1), ("not_vegetated", 0), ("no_data", 9)]
YEAR_CLASSES = [("seasons_0", 0), ("seasons_1", 1), ("seasons_2", 2), ("seasons_3", 3),
                ("seasons_4", 4), ("no_data", 9)]


def aoi_areas(aoi_grid, years: List[int], cfg: Config, include_monthly=True,
              maps: bool = True):
    """Area tables (and optional annual maps) for an AOI from cached tiles."""
    tiles = tiles_for(aoi_grid, cfg)
    # area accumulators: key (year, level, period) -> array[class(10) x crop(2)] in ha
    acc = defaultdict(lambda: np.zeros((10, 2), np.float64))

    # map mosaic extent = AOI bounds snapped to the grid
    if maps:
        minx, miny, maxx, maxy = aoi_grid.bounds
        x0 = cfg.origin_x + math.floor((minx - cfg.origin_x) / cfg.pixel) * cfg.pixel
        y1 = cfg.origin_y + math.ceil((maxy - cfg.origin_y) / cfg.pixel) * cfg.pixel
        x1 = cfg.origin_x + math.ceil((maxx - cfg.origin_x) / cfg.pixel) * cfg.pixel
        y0 = cfg.origin_y + math.floor((miny - cfg.origin_y) / cfg.pixel) * cfg.pixel
        W, H = int(round((x1 - x0) / cfg.pixel)), int(round((y1 - y0) / cfg.pixel))
        mosaic = np.full((len(years), H, W), TIF_OUTSIDE, np.uint8)
        mosaic_tf = Affine(cfg.pixel, 0, x0, 0, -cfg.pixel, y1)

    for t in tiles:
        inside = aoi_pixel_mask(aoi_grid, t, cfg)
        if not inside.any():
            continue
        px_ha = pixel_area_ha(t, cfg)
        if maps:
            left, _, _, top = tile_bounds(t, cfg)
            c0 = int(round((left - x0) / cfg.pixel))
            r0 = int(round((y1 - top) / cfg.pixel))
            # overlap of tile with mosaic
            tr0, tc0 = max(0, -r0), max(0, -c0)
            tr1 = min(cfg.tile_px, H - r0)
            tc1 = min(cfg.tile_px, W - c0)
        for yi, y in enumerate(years):
            bands = _load(_path(cfg.ndvi_dir, y, t))
            crop = _load(_path(cfg.crop_dir, mask_year_for(y, cfg), t)).astype(bool)
            cl = classify(bands, cfg)
            crop_in = crop[inside].astype(np.intp)

            def add(level, period, arr):
                a = acc[(y, level, period)]
                np.add.at(a, (arr[inside].astype(np.intp), crop_in), px_ha)

            if include_monthly:
                for i, mc in enumerate(cl["months"]):
                    add("month", i + 1, mc)
            for i, sc in enumerate(cl["seasons"]):
                add("season", i + 1, sc)
            add("year", 0, cl["annual"])

            if maps and tr1 > tr0 and tc1 > tc0:
                ci = cl["annual"].copy()
                ci[ci == 9] = TIF_NO_DATA
                ci[~crop] = TIF_NOT_CROP
                ci[~inside] = TIF_OUTSIDE
                sub = ci[tr0:tr1, tc0:tc1]
                ins = inside[tr0:tr1, tc0:tc1]
                dst = mosaic[yi, r0 + tr0:r0 + tr1, c0 + tc0:c0 + tc1]
                dst[ins] = sub[ins]

    rows = {"month": [], "season": [], "year": []}
    for y in years:
        my = mask_year_for(y, cfg)
        base = {"year": y, "mask_year": my, "mask_fallback": int(my != y)}
        if include_monthly:
            for m in range(1, 13):
                a = acc[(y, "month", m)]
                for name, code in PERIOD_CLASSES:
                    rows["month"].append(dict(base, month=m, month_name=MONTH_NAMES[m - 1],
                                              **{"class": name}, unit="ha",
                                              total_ha=a[code].sum(), crop_ha=a[code, 1]))
        for i, (sname, mlist) in enumerate(cfg.seasons):
            a = acc[(y, "season", i + 1)]
            for name, code in PERIOD_CLASSES:
                rows["season"].append(dict(base, season_no=i + 1, season=sname,
                                           months="-".join(MONTH_NAMES[x - 1] for x in mlist),
                                           **{"class": name}, unit="ha",
                                           total_ha=a[code].sum(), crop_ha=a[code, 1]))
        a = acc[(y, "year", 0)]
        for name, code in YEAR_CLASSES:
            rows["year"].append(dict(base, **{"class": name}, unit="ha",
                                     total_ha=a[code].sum(), crop_ha=a[code, 1]))
        tot = [a[k].sum() for k in range(5)]
        crp = [a[k, 1] for k in range(5)]
        for name, ft in (("vegetated_1plus", lambda v: sum(v[1:5])),
                         ("multi_season_2plus", lambda v: sum(v[2:5])),
                         ("intensity_index", lambda v: (100.0 * sum(k * v[k] for k in range(1, 5))
                                                        / sum(v[1:5])) if sum(v[1:5]) > 0 else 0.0)):
            rows["year"].append(dict(base, **{"class": name},
                                     unit="index" if name == "intensity_index" else "ha",
                                     total_ha=ft(tot), crop_ha=ft(crp)))

    result = {"rows": rows, "tiles": tiles}
    if maps:
        result["maps"] = (mosaic, mosaic_tf)
    return result


def _write_csv(path, rows, cols):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            r = dict(r)
            for k in ("total_ha", "crop_ha"):
                r[k] = round(float(r[k]), 4)
            w.writerow(r)


def run_aoi(aoi_geojson, start_year: int, end_year: int, cfg: Config,
            out_dir: str = "out", prefix: str = "aoi", include_monthly: bool = True,
            maps: bool = True, fetch: bool = True, progress=print):
    """Fetch missing tiles, then write monthly / seasonal / annual CSVs and maps."""
    years = list(range(max(start_year, 2017), end_year + 1))
    aoi_grid = aoi_to_grid(aoi_geojson, cfg)
    tiles = tiles_for(aoi_grid, cfg)
    if fetch:
        s = ensure_cache(tiles, years, cfg, progress=progress)
        if progress:
            progress("{} cells x {} years: {} reused from existing cache, {} EE block requests"
                     .format(len(tiles), len(years), s["reused_from_existing_cache"],
                             s["ee_requests"]))
    res = aoi_areas(aoi_grid, years, cfg, include_monthly=include_monthly, maps=maps)

    os.makedirs(out_dir, exist_ok=True)
    tag = "{}_{}".format(years[0], years[-1])
    tail = ["class", "unit", "total_ha", "crop_ha", "mask_year", "mask_fallback"]
    if include_monthly:
        _write_csv(os.path.join(out_dir, "{}_monthly_area_{}.csv".format(prefix, tag)),
                   res["rows"]["month"], ["year", "month", "month_name"] + tail)
    _write_csv(os.path.join(out_dir, "{}_seasonal_area_{}.csv".format(prefix, tag)),
               res["rows"]["season"], ["year", "season_no", "season", "months"] + tail)
    _write_csv(os.path.join(out_dir, "{}_annual_area_{}.csv".format(prefix, tag)),
               res["rows"]["year"], ["year"] + tail)

    if maps:
        import rasterio
        mosaic, tf = res["maps"]
        path = os.path.join(out_dir, "{}_crop_intensity_{}.tif".format(prefix, tag))
        with rasterio.open(path, "w", driver="GTiff", width=mosaic.shape[2],
                           height=mosaic.shape[1], count=mosaic.shape[0], dtype="uint8",
                           crs=cfg.grid_crs, transform=tf, nodata=TIF_OUTSIDE,
                           compress="deflate", tiled=True) as dst:
            dst.write(mosaic)
            for i, y in enumerate(years):
                dst.set_band_description(i + 1, "ci_{}".format(y))
    return res
