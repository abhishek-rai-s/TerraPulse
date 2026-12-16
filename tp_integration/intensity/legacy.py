"""Reader for TerraPulse's existing monthly 1 km cell cache.

Returns, for a cell (cx, cy) and year, {"max_ndvi", "n_valid", "n_above"},
each (12, H, W) with row 0 at the cell's north edge (max_ndvi NaN = no data),
or None when the cell / year is not in the existing cache (the engine then
fetches it from EE).

Configured by [intensity.legacy_cache] in settings.toml; see
settings_intensity.toml for the options.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional

import numpy as np

from . import engine


def _read_geotiff(path: str, band, H: int, W: int, cell, cfg, check: bool) -> np.ndarray:
    """Read one variable; `band` = band description, 1-based index, or all bands."""
    import rasterio
    with rasterio.open(path) as ds:
        if check:
            want = engine.tile_transform(cell, cfg)
            got = ds.transform
            if (ds.width, ds.height) != (W, H) or any(
                    abs(a - b) > 1e-6 for a, b in zip(got[:6], want[:6])):
                raise ValueError(
                    "Legacy file %s is not aligned to cell %s: transform %s size %sx%s, "
                    "expected %s size %sx%s. Check origin_x/origin_y/cell_px and "
                    "cell_id_template." % (path, cell, tuple(got[:6]), ds.width, ds.height,
                                           tuple(want[:6]), W, H))
        if isinstance(band, int):
            idx = [band]
        elif band in (ds.descriptions or ()):
            idx = [list(ds.descriptions).index(band) + 1]
        elif ds.count in (1, 12):
            idx = list(range(1, ds.count + 1))  # single variable per file
        else:
            raise ValueError("%s: band '%s' not found (descriptions %s)"
                             % (path, band, ds.descriptions))
        arr = ds.read(idx).astype(np.float32)
        nd = ds.nodata
        if nd is not None:
            arr[arr == nd] = np.nan
    return arr


def _read_npz(path: str, key: str) -> np.ndarray:
    with np.load(path) as z:
        return np.asarray(z[key], dtype=np.float32)


def make_loader(opts: Dict[str, Any]) -> Optional[Callable]:
    """Build engine.legacy_loader from [intensity.legacy_cache] settings."""
    if not opts or not opts.get("enabled", False):
        return None

    fmt = opts.get("format", "geotiff").lower()
    path_t = opts["path_template"]
    cell_t = opts.get("cell_id_template", "{cx}_{cy}")
    one_file = bool(opts.get("months_in_one_file", False))
    names = {"max_ndvi": opts.get("band_max", "max_ndvi"),
             "n_valid": opts.get("band_n_valid", "n_valid"),
             "n_above": opts.get("band_n_above", "n_above")}
    nodata = opts.get("nodata", None)
    scale = float(opts.get("scale", 1.0))
    offset = float(opts.get("offset", 0.0))
    check = bool(opts.get("check_alignment", True))

    def read(path, band, cell, cfg):
        if fmt == "geotiff":
            return _read_geotiff(path, band, cfg.tile_px, cfg.tile_px, cell, cfg, check)
        if fmt == "npz":
            return _read_npz(path, band)
        raise ValueError("legacy_cache.format must be 'geotiff' or 'npz'")

    def read_var(var, year, cell, cfg) -> Optional[np.ndarray]:
        cx, cy = cell
        cell_id = cell_t.format(cx=cx, cy=cy)
        band = names[var]
        T = cfg.tile_px
        if one_file:
            path = path_t.format(year=year, month=0, cx=cx, cy=cy, cell_id=cell_id,
                                 var=band)
            if not os.path.exists(path):
                return None
            arr = read(path, band, cell, cfg)
            if arr.ndim != 3 or arr.shape[0] != 12:
                raise ValueError("%s [%s]: expected 12 monthly layers, got shape %s"
                                 % (path, band, arr.shape))
        else:
            layers, found = [], False
            for m in range(1, 13):
                path = path_t.format(year=year, month=m, cx=cx, cy=cy, cell_id=cell_id,
                                     var=band)
                if os.path.exists(path):
                    a = read(path, band, cell, cfg)
                    layers.append(a[0] if a.ndim == 3 else a)
                    found = True
                else:
                    layers.append(np.full((T, T), np.nan, np.float32))
            if not found:
                return None
            arr = np.stack(layers)
        arr = arr.astype(np.float32)
        if arr.shape[1:] != (T, T):
            raise ValueError("Legacy cell %s/%s [%s] has shape %s, expected %s"
                             % (year, cell, band, arr.shape[1:], (T, T)))
        if nodata is not None:
            arr[arr == float(nodata)] = np.nan
        return arr

    def loader(year: int, cell, cfg) -> Optional[Dict[str, np.ndarray]]:
        mx = read_var("max_ndvi", year, cell, cfg)
        if mx is None:
            return None
        nv = read_var("n_valid", year, cell, cfg)
        na = read_var("n_above", year, cell, cfg)
        if nv is None or na is None:
            raise ValueError("Legacy cell %s/%s has max_ndvi but no n_valid / n_above"
                             % (year, cell))
        return {"max_ndvi": mx * scale + offset,
                "n_valid": np.nan_to_num(nv, nan=0),
                "n_above": np.nan_to_num(na, nan=0)}

    return loader
