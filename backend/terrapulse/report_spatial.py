"""Report-time raster overlays for Chapter 7.3 (cross-indicator associations).

Kept separate from api.py so the route only needs one extra call. Never raises:
if a raster is missing or the overlay fails, it returns an explanation that the
report shows in the "Terrain × surface water" card.
"""
from __future__ import annotations

import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from .report import _raster_path, compute_water_terrain_overlap_from_files


def _analysis_dir(analyses_dir: Path, analyses: dict, key: str) -> Path | None:
    analysis_id = (analyses.get(key) or {}).get("id")
    return Path(analyses_dir) / str(analysis_id) if analysis_id else None


def _resolve(base: Path | None, relative: Any) -> Path | None:
    path = _raster_path(relative)
    if not path or base is None:
        return None
    candidate = Path(path) if Path(path).is_absolute() else base / path
    return candidate if candidate.is_file() else None


def _water_intensity_path(base: Path | None, water_result: dict, year: int | None) -> tuple[Any, int | None]:
    """Find the saved annual water-persistence GeoTIFF.

    Tries the requested year first, then falls back to the latest year that is
    actually on disk anywhere under the water analysis folder.
    """
    if base is None:
        return None, year
    rasters = water_result.get("rasters") or {}
    if year is not None:
        for key in (f"annual:{year}", f"annual_water_intensity_{year}", "annual_water_intensity"):
            found = _resolve(base, rasters.get(key))
            if found:
                return found, year
    # Any raster entry whose file name looks like annual_water_intensity_<year>.tif
    on_disk: dict[int, Path] = {}
    for value in rasters.values():
        found = _resolve(base, value)
        if found:
            _collect(found, on_disk)
    if base.is_dir():
        for found in base.rglob("annual_water_intensity_*.tif"):
            _collect(found, on_disk)
        if not on_disk:  # GeoTIFF only kept inside the download zip: read it in place via GDAL /vsizip/
            for archive in base.rglob("*.zip"):
                _collect_from_zip(archive, on_disk)
    if not on_disk:
        return None, year
    chosen = year if year in on_disk else max(on_disk)
    return on_disk[chosen], chosen


def _year_of(name: str) -> int | None:
    stem = PurePosixPath(name).stem
    if not stem.startswith("annual_water_intensity_"):
        return None
    try:
        return int(stem.rsplit("_", 1)[1])
    except ValueError:
        return None


def _collect(path: Path, into: dict[int, Any]) -> None:
    year = _year_of(path.name)
    if year is not None:
        into[year] = path


def _collect_from_zip(archive: Path, into: dict[int, Any]) -> None:
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
    except (OSError, zipfile.BadZipFile):
        return
    for name in names:
        year = _year_of(name)
        if year is not None and name.lower().endswith(".tif") and year not in into:
            into[year] = f"/vsizip/{archive.resolve().as_posix()}/{name}"


def _overlay_year(water: dict) -> int | None:
    """Latest year whose annual water map covers at least half the AOI (else latest year with any data)."""
    rows = [row for row in water.get("annual") or [] if isinstance(row.get("year"), int) and row.get("valid_pixels")]
    good = [row["year"] for row in rows if (row.get("coverage_pct") or 0) >= 50]
    if good:
        return max(good)
    return max((row["year"] for row in rows), default=None)


def report_spatial_inputs(*, analyses_dir: Path, analyses: dict, results: dict, geometry: dict,
                          runoff: dict | None, settings: Any = None, water_store: Any = None,
                          water_context: Any = None) -> dict:
    """settings, water_store and water_context are what api.py passes to water_layer_image:
    S, svc.water_store and ctx_of (the function, or a ctx already built from the water analysis row).
    When given, the water map is rebuilt in memory from the cached monthly metrics (nothing stored)."""
    terrain = results.get("terrain") or {}
    water = results.get("water") or {}
    if not terrain or not water:
        return {"water_terrain_error": "Terrain and surface-water analyses are both needed for the overlay."}

    precomputed = water.get("terrain_overlap")  # computed in memory during the water run, no raster stored
    if isinstance(precomputed, dict) and "seasonal_water_pixels" in precomputed:
        return {"water_terrain": precomputed}

    terrain_dir = _analysis_dir(analyses_dir, analyses, "terrain")
    water_dir = _analysis_dir(analyses_dir, analyses, "water")
    rasters = terrain.get("rasters") or {}
    slope_path = _resolve(terrain_dir, rasters.get("slope_degrees"))
    twi_path = _resolve(terrain_dir, rasters.get("twi_class"))
    water_year = _overlay_year(water)

    # Preferred: rebuild the annual water map in memory from the cached Dynamic World metrics.
    if settings is not None and water_store is not None and water_context is not None and water_year is not None:
        if slope_path is None or twi_path is None:
            missing = [n for n, p in (("slope", slope_path), ("TWI class", twi_path)) if p is None]
            return {"water_terrain_error": "Terrain GeoTIFF not found for: " + ", ".join(missing) + "."}
        try:
            from .report import compute_water_terrain_overlap_from_array
            from .water import CLASS_NODATA, annual_intensity_in_memory
            statuses = {row["month"]: row["status"] for row in water.get("monthly") or [] if row.get("month")}
            ctx = water_context(analyses["water"]) if callable(water_context) else water_context
            intensity, ctx = annual_intensity_in_memory(settings, water_store, ctx, water_year, statuses)
            return {"water_terrain": compute_water_terrain_overlap_from_array(
                water_seasons=intensity, water_transform=ctx.transform, water_crs=ctx.crs,
                water_nodata=CLASS_NODATA, slope_degrees_path=str(slope_path), twi_class_path=str(twi_path),
                aoi_geometry=geometry, runoff=runoff, water_year=water_year)}
        except Exception as exc:  # the report must still build
            return {"water_terrain_error": f"Overlay failed: {exc}"}

    # Fallback: a saved GeoTIFF (or one inside the download zip).
    water_path, water_year = _water_intensity_path(water_dir, water, water_year)

    missing = [name for name, path in (("slope", slope_path), ("TWI class", twi_path),
                                       (f"annual water intensity {water_year}", water_path)) if path is None]
    if missing:
        where = f" (searched {water_dir})" if water_path is None and water_dir else ""
        return {"water_terrain_error": "Saved GeoTIFF not found for: " + ", ".join(missing) + where + "."}
    try:
        return {"water_terrain": compute_water_terrain_overlap_from_files(
            slope_degrees_path=str(slope_path), twi_class_path=str(twi_path), water_seasons_path=str(water_path),
            aoi_geometry=geometry, runoff=runoff, water_year=water_year)}
    except Exception as exc:  # the report must still build
        return {"water_terrain_error": f"Overlay failed: {exc}"}