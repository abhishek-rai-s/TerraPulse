"""Crop results of one vegetation analysis on one land-cover (site profile) analysis.

Three products, built together in one pass over the monthly vegetation store and saved next to the vegetation
analysis, so the report and the dashboard only read them:

    calendar      crop intensity by calendar seasons (0-4 vegetated seasons on cropland), crop_intensity.py
    agricultural  Kharif / Rabi / Zaid season combinations on cropland per agricultural year (June-May)
    monthly_green green area on cropland per month (the report's water-cycle indicator)

Built by the "crop" step of an analysis batch. A batch run before that step existed gets them built on first
use (report or dashboard) and saved, so this happens once.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
from pathlib import Path

import numpy as np

from .db import hash_json

log = logging.getLogger("terrapulse.crop_results")

CROP_RESULTS_VERSION = "crop-results-v1"
RESULTS_FILE = "crop_results.json"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def crop_dir(S, vegetation_id: str, area_id: str) -> Path:
    """Crop rasters and results sit next to the vegetation analysis, one folder per land-cover analysis."""
    return S.analyses_dir / vegetation_id / "crop_intensity" / area_id


def calendar_raster_path(S, vegetation_id: str, area_id: str, year: int) -> Path:
    return crop_dir(S, vegetation_id, area_id) / "rasters" / f"crop_intensity_{int(year)}.tif"


def agri_raster_path(S, vegetation_id: str, area_id: str, year: int) -> Path:
    """Raster of the agricultural year starting in `year`."""
    return crop_dir(S, vegetation_id, area_id) / "rasters" / f"agri_crop_{int(year)}.tif"


def last_complete_month(today: dt.date | None = None) -> str:
    """Label of the latest month that has ended."""
    today = today or dt.date.today()
    year, month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    return f"{year:04d}-{month:02d}"


def _completed_result(S, row) -> dict | None:
    if not row or row.get("status") != "completed":
        return None
    try:
        return json.loads((S.analyses_dir / row["id"] / "result.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def crop_inputs(S, area_result: dict | None) -> tuple[int, dict[int, str]] | None:
    """(Crops class code, {land-cover year: cache key}) when the land cover can serve as a crop mask."""
    from .area_profile import SOURCE_COLLECTION, year_product_hash
    from .crop_intensity import crops_class_code
    if not area_result or area_result.get("source", {}).get("collection") != SOURCE_COLLECTION:
        return None
    cache_keys = {year: area_result.get("cache_keys", {}).get(str(year))
                  for year in sorted(int(y) for y in area_result.get("years", []))}
    if not cache_keys or any(key != year_product_hash(S, year) for year, key in cache_keys.items()):
        return None
    return crops_class_code(area_result.get("classes") or None), cache_keys


def crop_land_cover(S, grid, db, store, geometry: dict, ctx, cache_keys: dict[int, str]) -> dict[int, np.ndarray] | None:
    """Land-cover class arrays per year from the cell cache, or None when a year is not fully cached."""
    from .area_profile import _assemble_year, year_cache_state
    from .lulc_source import LULCProvider
    cells = store.request_cells(geometry)
    land_cover = {}
    for year, cache_key in cache_keys.items():
        if year_cache_state(S, db, grid, cells, year, cache_key) != "available":
            log.warning("Land cover for %s is not fully cached; crop results skipped", year)
            return None
        land_cover[year] = _assemble_year(S, grid, db, LULCProvider(settings=S), cache_key, year, cells, ctx, [])
    return land_cover


def _key(S, veg_row, area_row, veg_result, inputs, today) -> str:
    from .crop_intensity import AGRI_VERSION, CROP_GREEN_VERSION, CROP_INTENSITY_VERSION, agri_years
    crops_code, cache_keys = inputs
    y0, y1 = (int(year) for year in veg_result["years"])
    return hash_json({"version": [CROP_RESULTS_VERSION, CROP_INTENSITY_VERSION, AGRI_VERSION, CROP_GREEN_VERSION],
                      "vegetation": veg_row["id"], "area": area_row["id"], "lulc": cache_keys, "crops": crops_code,
                      "finished": [veg_row.get("finished"), area_row.get("finished")],
                      "years": veg_result.get("years"), "agri_seasons": S.agri_seasons,
                      # changes only when another agricultural year has ended (once a year)
                      "agri_years": agri_years(y0, y1, S.agri_seasons, last_complete_month(today))})


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def crop_results(S, grid, db, store, vegetation_id: str | None, area_id: str | None, *, today: dt.date | None = None,
                 build: bool = True, progress=lambda *args: None) -> dict | None:
    """Saved crop results for these two analyses, built and saved first when missing or out of date (unless
    build is False). None when either analysis is not usable or the land cover is not a usable crop mask."""
    if not vegetation_id or not area_id:
        return None
    veg_row, area_row = db.get_analysis(vegetation_id), db.get_analysis(area_id)
    veg_result, area_result = _completed_result(S, veg_row), _completed_result(S, area_row)
    if not veg_result or not area_result or not veg_result.get("annual"):
        return None
    inputs = crop_inputs(S, area_result)
    if inputs is None:
        return None
    key = _key(S, veg_row, area_row, veg_result, inputs, today)
    path = crop_dir(S, vegetation_id, area_id) / RESULTS_FILE
    saved = _load(path, key)
    if saved is not None or not build:
        return saved
    with _lock(key):
        saved = _load(path, key)            # another request may have built it while this one waited
        if saved is not None:
            return saved
        result = _build(S, grid, db, store, veg_row, area_row, veg_result, area_result, inputs, today, progress)
        if result is None:
            return None
        result["key"] = key
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".partial")
        temporary.write_text(json.dumps(result), encoding="utf-8")
        os.replace(temporary, path)
        return result


def _load(path: Path, key: str) -> dict | None:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return saved if saved.get("key") == key else None


def _build(S, grid, db, store, veg_row, area_row, veg_result, area_result, inputs, today, progress) -> dict | None:
    from .analysis import (HAVE, add_season_month, analysis_thresholds, annual_categories_from_store,
                           load_annual_categories, month_arrays, new_season_acc, prepare, save_annual_categories,
                           season_class, write_tif)
    from .crop_intensity import (NOT_CROPLAND, agri_combination, agri_year_label, agri_year_months, agri_years,
                                 compute_agri_crop_intensity, compute_crop_intensity, monthly_crop_green)
    crops_code, cache_keys = inputs
    geometry = json.loads(veg_row["geometry"])
    ctx = prepare(S, grid, geometry)
    land_cover = crop_land_cover(S, grid, db, store, geometry, ctx, cache_keys)
    if land_cover is None:
        return None
    th = analysis_thresholds(S, veg_row["id"])
    shape = ctx.mask.shape
    monthly = veg_result.get("monthly") or []
    statuses = {month["month"]: month["status"] for month in monthly}
    y0, y1 = (int(year) for year in veg_result["years"])

    # Agricultural seasons: label -> (agricultural year, season) for every complete agricultural year.
    agri_list = agri_years(y0, y1, S.agri_seasons, last_complete_month(today))
    agri_label = {label: (year, season) for year in agri_list
                  for season, labels in agri_year_months(year, S.agri_seasons).items() for label in labels}
    agri_by_year: dict[int, np.ndarray | None] = {}
    current: dict = {"year": None, "accs": None}

    def finish_agri_year():
        if current["year"] is None:
            return
        combination = agri_combination({season: season_class(acc, th) for season, acc in current["accs"].items()})
        agri_by_year[current["year"]] = combination if np.any((combination != 255) & ctx.mask) else None
        current.update(year=None, accs=None)

    # One read of each month serves both the monthly cropland green cover and the agricultural seasons.
    green = []
    for n, month in enumerate(sorted(monthly, key=lambda row: row["month"]), 1):
        label = month["month"]
        progress("crop_months", n, len(monthly), label)
        agri = agri_label.get(label)
        if current["year"] is not None and (agri is None or agri[0] != current["year"]):
            finish_agri_year()
        if agri is not None and current["year"] is None:
            current.update(year=agri[0], accs={season: new_season_acc(shape) for season in S.agri_seasons})
        if statuses.get(label) not in HAVE:
            continue
        cls, mx, mn, n_valid, n_above = month_arrays(store, th, label, ctx)
        if agri is not None:
            add_season_month(current["accs"][agri[1]], cls, mx, mn, n_valid, n_above)
        green += monthly_crop_green([month], lambda _label: cls, land_cover, crops_code, ctx.mask, ctx.row_area)
    finish_agri_year()
    for year in agri_list:
        agri_by_year.setdefault(year, None)

    # Calendar seasons: the vegetation analysis saved each year's season-count map; older analyses rebuild it
    # once from the monthly store and save it.
    vegetation = {}
    veg_years = sorted(int(row["year"]) for row in veg_result.get("annual", []) if row.get("year") is not None)
    for year in veg_years:
        categories = load_annual_categories(S, veg_row["id"], year, shape)
        if categories is None:
            categories = annual_categories_from_store(S, store, th, year, statuses, shape, ctx, today)
            try:
                save_annual_categories(S, veg_row["id"], year, categories)
            except OSError as exc:
                log.warning("Annual vegetation categories for %s could not be saved: %s", year, exc)
        vegetation[year] = categories

    crops_km2 = {int(row["year"]): float(item["area_km2"])
                 for row in area_result.get("annual", []) for item in row.get("classes", [])
                 if int(item.get("code", -1)) == crops_code}
    calendar_path = lambda year: calendar_raster_path(S, veg_row["id"], area_row["id"], year)
    agri_path = lambda year: agri_raster_path(S, veg_row["id"], area_row["id"], year)
    calendar_path(0).parent.mkdir(parents=True, exist_ok=True)

    def write_calendar(year, mask_year, array):
        write_tif(calendar_path(year), array, ctx, 255,
                  f"Crop intensity {year} (land-cover mask {mask_year}): 0-4 vegetated seasons on Crops cells, "
                  f"{NOT_CROPLAND} not cropland, 255 no data")

    def write_agri(year, mask_year, array):
        write_tif(agri_path(year), array, ctx, 255,
                  f"Crop season combinations {agri_year_label(year)} (land-cover mask {mask_year}): bits 1 Kharif, "
                  f"2 Rabi, 4 Zaid (0 no crop) on Crops cells, {NOT_CROPLAND} not cropland, 255 no data")

    calendar = compute_crop_intensity(vegetation, land_cover, crops_code, ctx.mask, ctx.row_area,
                                      lulc_crops_km2=crops_km2, write_raster=write_calendar, log=log.warning)
    agricultural = compute_agri_crop_intensity(agri_by_year, land_cover, crops_code, ctx.mask, ctx.row_area,
                                               agri_seasons=S.agri_seasons, write_raster=write_agri)
    return {"version": CROP_RESULTS_VERSION, "vegetation_id": veg_row["id"], "area_profile_id": area_row["id"],
            "calendar": calendar, "agricultural": agricultural, "monthly_green": green}
