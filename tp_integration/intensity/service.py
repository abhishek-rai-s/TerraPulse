"""TerraPulse entry points for vegetation / crop intensity.

    from intensity import service
    service.init("settings.toml")                      # once at app start
    res = service.run(aoi_geojson, 2017, 2025, out_dir="out/aoi_42", prefix="aoi_42")
    res["summary"]      # per-year stats with the original pipeline's names
    res["change"]       # first vs last year with its own land-cover map
    res["files"]        # paths of the CSVs and the GeoTIFF

    service.prewarm(region_geojson, 2017, 2025)        # background cache filling
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from . import config as _config
from . import engine
from . import legacy as _legacy

_STATE: Dict[str, Any] = {}


def init(settings_path: str = "settings.toml", init_ee: bool = True):
    """Load settings, hook up the legacy cache reader, initialise Earth Engine."""
    cfg, legacy_opts, project = _config.load(settings_path)
    engine.legacy_loader = _legacy.make_loader(legacy_opts)
    if init_ee:
        import ee
        ee.Initialize(project=project or None,
                      opt_url="https://earthengine-highvolume.googleapis.com")
    _STATE["cfg"] = cfg
    return cfg


def _cfg() -> engine.Config:
    if "cfg" not in _STATE:
        raise RuntimeError("call intensity.service.init(settings_path) first")
    return _STATE["cfg"]


def cells_for(aoi_geojson) -> List[tuple]:
    """1 km cells (cx, cy) an AOI touches."""
    cfg = _cfg()
    return engine.tiles_for(engine.aoi_to_grid(aoi_geojson, cfg), cfg)


def prewarm(region_geojson, start_year: int, end_year: int, progress=print) -> Dict[str, int]:
    """Fill the cache for a whole region (e.g. a district) ahead of user AOIs."""
    cfg = _cfg()
    years = list(range(max(start_year, 2017), end_year + 1))
    return engine.ensure_cache(cells_for(region_geojson), years, cfg, progress=progress)


def summary_from_rows(annual_rows: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Per-year statistics using the original pipeline's names (cropland only
    unless prefixed total_)."""
    by_year: Dict[int, Dict[str, Dict[str, Any]]] = {}
    for r in annual_rows:
        by_year.setdefault(r["year"], {})[r["class"]] = r
    out = {}
    for y, d in sorted(by_year.items()):
        g = lambda cls, col="crop_ha": float(d[cls][col]) if cls in d else 0.0
        cropland = sum(g("seasons_%d" % k) for k in range(5)) + g("no_data")
        multi_total = g("multi_season_2plus", "total_ha")
        any_row = next(iter(d.values()))
        out[y] = {
            "year": y,
            "mask_year": any_row["mask_year"],
            "mask_fallback": bool(any_row["mask_fallback"]),
            "cropland_ha": cropland,
            "cropped_ha": g("vegetated_1plus"),
            "multi_season_ha": g("multi_season_2plus"),
            "fallow_ha": g("seasons_0"),
            "cropland_no_data_ha": g("no_data"),
            "cropping_intensity": g("intensity_index"),
            "multi_veg_on_cropland_pct": (100.0 * g("multi_season_2plus") / multi_total
                                          if multi_total > 0 else 0.0),
            "total_vegetated_ha": g("vegetated_1plus", "total_ha"),
            "total_multi_season_ha": multi_total,
            "total_intensity_index": g("intensity_index", "total_ha"),
        }
    return out


def change_first_last(summary: Dict[int, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Change between the first and last years that have their own land-cover map."""
    own = [y for y, s in summary.items() if not s["mask_fallback"]]
    if len(own) < 2:
        return None
    a, b = summary[min(own)], summary[max(own)]
    keys = ["cropland_ha", "cropped_ha", "multi_season_ha", "fallow_ha",
            "cropping_intensity", "multi_veg_on_cropland_pct"]
    return {
        "first_year": a["year"], "last_year": b["year"],
        "metrics": {k: {"first": a[k], "last": b[k], "change": b[k] - a[k],
                        "change_pct": (100.0 * (b[k] - a[k]) / a[k]) if a[k] else None}
                    for k in keys},
    }


def run(aoi_geojson, start_year: int, end_year: int, out_dir: str = "out",
        prefix: str = "aoi", include_monthly: bool = True, maps: bool = True,
        fetch: bool = True, progress=print) -> Dict[str, Any]:
    """Areas (monthly / seasonal / annual CSVs), annual map, and summary for an AOI."""
    cfg = _cfg()
    res = engine.run_aoi(aoi_geojson, start_year, end_year, cfg, out_dir=out_dir,
                         prefix=prefix, include_monthly=include_monthly, maps=maps,
                         fetch=fetch, progress=progress)
    years = list(range(max(start_year, 2017), end_year + 1))
    tag = "{}_{}".format(years[0], years[-1])
    files = {
        "seasonal_csv": os.path.join(out_dir, "{}_seasonal_area_{}.csv".format(prefix, tag)),
        "annual_csv": os.path.join(out_dir, "{}_annual_area_{}.csv".format(prefix, tag)),
    }
    if include_monthly:
        files["monthly_csv"] = os.path.join(out_dir, "{}_monthly_area_{}.csv".format(prefix, tag))
    if maps:
        files["map_tif"] = os.path.join(out_dir, "{}_crop_intensity_{}.tif".format(prefix, tag))
    summ = summary_from_rows(res["rows"]["year"])
    return {"summary": summ, "change": change_first_last(summ), "files": files,
            "rows": res["rows"], "cells": res["tiles"]}
