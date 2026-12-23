"""Crop intensity: annual vegetation persistence (0-4 vegetated seasons) kept only on cropland.

For every vegetation year Y the land-cover map of the same year is used as the crop mask; years after
the last land-cover map reuse the latest map (e.g. 2026 vegetation uses the 2025 mask). Only the
land-cover class named "Crops" counts as cropland: flooded vegetation, trees, rangeland and the other
classes are excluded.

Both rasters are on the shared TerraPulse processing grid (10 m). Land cover is placed on that grid by
sampling the source class at each grid-cell centre (nearest neighbour, see area_profile._assemble_year),
so class values are never interpolated.

Cell values of a crop-intensity raster:
    0-4           number of seasons classified as vegetated (cropland cells only)
    NOT_CROPLAND  not mapped as Crops in the mask year: not drawn on the map and not charted
    CLASS_NODATA  cropland with no known season (counts as "No data", like the vegetation chart),
                  and every cell outside the area of interest
"""
from __future__ import annotations

from typing import Callable, Iterable, Mapping

import numpy as np

from .core import CLASS_NODATA, CLASS_VEG
# CLASS_NODATA (255) is also the "no season observed" value of agricultural combination arrays (codes 0-7).
from .render import ANNUAL_CATEGORY_ITEMS

CROP_INTENSITY_VERSION = "crop-intensity-v1"
CROP_GREEN_VERSION = "crop-green-monthly-v1"
NOT_CROPLAND = 254
CROPS_CLASS_NAME = "crops"
NO_DATA_KEY = "no_data_km2"
CLASS_KEYS = [item["key"] for item in ANNUAL_CATEGORY_ITEMS]
# Relative difference between charted cropland and the land-cover Crops area that is logged.
AREA_CHECK_TOLERANCE = 0.01


def crops_class_code(classes: Iterable[Mapping] | Mapping[int, str] | None = None) -> int:
    """The land-cover code of the Crops class, read from a class list/lookup (never hard-coded)."""
    if classes is None:
        from .area_profile import CLASS_NAMES
        classes = CLASS_NAMES
    if isinstance(classes, Mapping):
        pairs = [(code, name) for code, name in classes.items()]
    else:
        pairs = [(item.get("code"), item.get("name")) for item in classes]
    for code, name in pairs:
        if str(name or "").strip().casefold() == CROPS_CLASS_NAME and code is not None:
            return int(code)
    raise ValueError("The land-cover classes have no 'Crops' class.")


def mask_year_for(year: int, lulc_years: Iterable[int]) -> int | None:
    """The land-cover year used as the crop mask for vegetation year `year`: the latest map not after it."""
    eligible = [int(y) for y in lulc_years if int(y) <= int(year)]
    return max(eligible) if eligible else None


def crop_intensity_array(vegetation: np.ndarray, land_cover: np.ndarray, crops_code: int,
                         mask: np.ndarray | None = None) -> np.ndarray:
    """Vegetation persistence where land cover is Crops, NOT_CROPLAND elsewhere, CLASS_NODATA outside `mask`."""
    if vegetation.shape != land_cover.shape:
        raise ValueError(f"Vegetation {vegetation.shape} and land-cover {land_cover.shape} grids differ.")
    crops = land_cover == crops_code
    out = np.where(crops, vegetation, NOT_CROPLAND).astype(np.uint8)
    if mask is not None:
        out[~mask] = CLASS_NODATA
    return out


def _area(selected: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> float:
    """Ground area in km² of the selected cells (same row-area weighting as the vegetation statistics)."""
    return float((selected & mask).sum(axis=1, dtype=np.float64) @ row_area)


def class_areas(categories: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> dict[str, float]:
    """km² per persistence class (0-4) plus no data; NOT_CROPLAND cells are not counted."""
    areas = {item["key"]: round(_area(categories == item["value"], mask, row_area), 4)
             for item in ANNUAL_CATEGORY_ITEMS}
    areas[NO_DATA_KEY] = round(_area(categories == CLASS_NODATA, mask, row_area), 4)
    return areas


def _share(part: float | None, whole: float | None) -> float | None:
    return round(100 * part / whole, 2) if part is not None and whole else None


def crop_statistics(areas: Mapping[str, float]) -> dict:
    """Cropland totals and the cropping-intensity index from the class areas of one crop raster."""
    by_value = {item["value"]: float(areas.get(item["key"]) or 0) for item in ANNUAL_CATEGORY_ITEMS}
    cropland = sum(by_value.values()) + float(areas.get(NO_DATA_KEY) or 0)
    cropped = sum(area for value, area in by_value.items() if value >= 1)
    multi = sum(area for value, area in by_value.items() if value >= 2)
    fallow = by_value.get(0, 0.0)
    gross = sum(value * area for value, area in by_value.items())
    return {
        "cropland_km2": round(cropland, 4),
        "cropped_km2": round(cropped, 4),
        "multi_season_km2": round(multi, 4),
        "multi_season_pct": _share(multi, cropland),
        "fallow_km2": round(fallow, 4),
        "fallow_pct": _share(fallow, cropland),
        "no_data_pct": _share(float(areas.get(NO_DATA_KEY) or 0), cropland),
        # gross / net vegetated cropland: 100 (all single season) to 400 (all year)
        "cropping_intensity_pct": round(100 * gross / cropped, 1) if cropped else None,
    }


def _vegetation_statistics(areas: Mapping[str, float], aoi_km2: float) -> dict:
    multi = sum(float(areas.get(item["key"]) or 0) for item in ANNUAL_CATEGORY_ITEMS if item["value"] >= 2)
    return {"multi_season_km2": round(multi, 4), "multi_season_pct": _share(multi, aoi_km2)}


def compute_crop_intensity(vegetation_by_year: Mapping[int, np.ndarray | None],
                           land_cover_by_year: Mapping[int, np.ndarray],
                           crops_code: int, mask: np.ndarray, row_area: np.ndarray, *,
                           lulc_crops_km2: Mapping[int, float] | None = None,
                           write_raster: Callable[[int, int, np.ndarray], None] | None = None,
                           log: Callable[[str], None] = lambda message: None) -> dict:
    """Per-year crop-intensity statistics for every vegetation year.

    `vegetation_by_year` maps each charted year to its 0-4/CLASS_NODATA persistence array (None for a
    year without a raster, which becomes a gap). `land_cover_by_year` maps land-cover years to class
    arrays on the same grid. `write_raster(year, mask_year, array)` is called for every crop raster.
    """
    mask = mask.astype(bool)
    aoi_km2 = _area(np.ones(mask.shape, bool), mask, row_area)
    lulc_years = sorted(int(y) for y in land_cover_by_year)
    annual = []
    for year in sorted(int(y) for y in vegetation_by_year):
        vegetation = vegetation_by_year[year]
        mask_year = mask_year_for(year, lulc_years)
        row: dict = {"year": year, "mask_year": mask_year, "mask_fallback": mask_year is not None and mask_year != year}
        if vegetation is None or mask_year is None:
            row.update({key: None for key in (*CLASS_KEYS, NO_DATA_KEY)})
            row["status_reason"] = ("No vegetation raster for this year." if vegetation is None
                                    else "No land-cover map on or before this year.")
            annual.append(row)
            continue
        crop = crop_intensity_array(vegetation, land_cover_by_year[mask_year], crops_code, mask)
        if write_raster is not None:
            write_raster(year, mask_year, crop)
        areas = class_areas(crop, mask, row_area)
        veg_areas = class_areas(np.where(mask, vegetation, CLASS_NODATA), mask, row_area)
        row.update(areas)
        row.update(crop_statistics(areas))
        row["vegetation"] = {**veg_areas, **_vegetation_statistics(veg_areas, aoi_km2)}
        reference = (lulc_crops_km2 or {}).get(mask_year)
        if reference:
            difference = row["cropland_km2"] - float(reference)
            row["lulc_crops_km2"] = round(float(reference), 4)
            if abs(difference) > AREA_CHECK_TOLERANCE * float(reference):
                log(f"Crop intensity {year}: cropland {row['cropland_km2']:.2f} km² differs from the "
                    f"{mask_year} land-cover Crops area {float(reference):.2f} km² by more than 1%.")
        annual.append(row)

    charted = [row for row in annual if row.get("cropland_km2") is not None]
    own_mask = [row for row in charted if not row["mask_fallback"]]
    summary: dict = {"crops_class": int(crops_code), "aoi_km2": round(aoi_km2, 4),
                     "has_cropland": any(row["cropland_km2"] > 0 for row in charted),
                     "fallback_years": [row["year"] for row in charted if row["mask_fallback"]],
                     "land_cover_years": lulc_years}
    if charted:
        latest = charted[-1]
        summary.update({
            "map_year": latest["year"], "map_mask_year": latest["mask_year"],
            "map_mask_fallback": latest["mask_fallback"],
            **{key: latest[key] for key in ("cropland_km2", "cropped_km2", "multi_season_km2", "multi_season_pct",
                                            "fallow_km2", "fallow_pct", "cropping_intensity_pct")},
            "vegetation_multi_season_km2": latest["vegetation"]["multi_season_km2"],
            "vegetation_multi_season_pct": latest["vegetation"]["multi_season_pct"],
            # share of all multi-season vegetation that lies on cropland
            "multi_season_on_cropland_pct": _share(latest["multi_season_km2"],
                                                   latest["vegetation"]["multi_season_km2"]),
        })
    if len(own_mask) >= 2:
        first, last = own_mask[0], own_mask[-1]
        summary["change"] = {
            "start_year": first["year"], "end_year": last["year"],
            "cropland_km2": round(last["cropland_km2"] - first["cropland_km2"], 4),
            "multi_season_km2": round(last["multi_season_km2"] - first["multi_season_km2"], 4),
        }
    return {"version": CROP_INTENSITY_VERSION, "not_cropland_value": NOT_CROPLAND,
            "no_data_value": CLASS_NODATA, "annual": annual, "summary": summary}


def monthly_crop_green(monthly: Iterable[Mapping], read_class: Callable[[str], np.ndarray],
                       land_cover_by_year: Mapping[int, np.ndarray], crops_code: int,
                       mask: np.ndarray, row_area: np.ndarray) -> list[dict]:
    """Green area (km²) on cropland for every month of a vegetation analysis that has a green-cover value.

    The crop mask is the land cover of the month's year (see mask_year_for). Status and observed share are
    the whole-area values, so cloud screening keeps the same months as total green cover and the crop series
    stays a like-for-like part of it. `read_class(label)` returns the month's vegetation class array.
    """
    mask = mask.astype(bool)
    crops: dict[int, np.ndarray] = {}
    rows = []
    for month in monthly:
        if month.get("vegetation_km2") is None:
            continue
        mask_year = mask_year_for(int(month["month"][:4]), land_cover_by_year)
        if mask_year is None:
            continue
        if mask_year not in crops:
            crops[mask_year] = mask & (land_cover_by_year[mask_year] == crops_code)
        cropland = crops[mask_year]
        classes = read_class(month["month"])
        if not np.any(cropland & (classes != CLASS_NODATA)):
            continue
        rows.append({"month": month["month"], "status": month.get("status"), "observed_pct": month.get("observed_pct"),
                     "mask_year": mask_year,
                     "crop_green_km2": round(_area(classes == CLASS_VEG, cropland, row_area), 4)})
    return rows


def crop_intensity_layer(categories: np.ndarray, title: str = "Crop Intensity"):
    """RGBA + legend: vegetation-intensity colours; NOT_CROPLAND and no data stay transparent."""
    from .render import annual_category_layer
    rgba, legend = annual_category_layer(categories, title)
    legend["items"].append({"label": "Not cropland (crop map only): basemap shown", "color": None,
                            "lineStyle": "hollow"})
    return rgba, legend


# ------------------------------------------------------------------ agricultural seasons (Kharif, Rabi, Zaid)
# An agricultural year starts in the first month of its first season (June for Kharif) and runs 12 months, so
# Rabi spans two calendar years: agricultural year 2023 ("2023-24") is June 2023 to May 2024. Each pixel gets
# the combination of seasons it was vegetated in, one bit per season; the season test is the vegetation rule
# applied to the season's combined monthly metrics, as for the calendar seasons. A season without any valid
# observation adds nothing (counted as not cropped); a pixel is no data only when no season was observed.
AGRI_VERSION = "agri-crop-intensity-v1"
AGRI_SEASON_BITS = {"kharif": 1, "rabi": 2, "zaid": 4}
AGRI_SEASON_LABELS = {"kharif": "Kharif", "rabi": "Rabi", "zaid": "Zaid"}
# Stacking and legend order and colours, as chosen by the user (2026-12-21).
AGRI_COMBINATION_ITEMS = [
    {"value": 0, "key": "no_crop_km2", "label": "No crop", "color": "#ece7dc"},
    {"value": 2, "key": "rabi_only_km2", "label": "Rabi only", "color": "#f2c14e"},
    {"value": 4, "key": "zaid_only_km2", "label": "Zaid only", "color": "#ee9cc4"},
    {"value": 1, "key": "kharif_only_km2", "label": "Kharif only", "color": "#8fd175"},
    {"value": 6, "key": "rabi_zaid_km2", "label": "Rabi + Zaid", "color": "#e0701b"},
    {"value": 3, "key": "kharif_rabi_km2", "label": "Rabi + Kharif", "color": "#1a7a33"},
    {"value": 5, "key": "kharif_zaid_km2", "label": "Zaid + Kharif", "color": "#b0306e"},
    {"value": 7, "key": "all_three_km2", "label": "Rabi + Zaid + Kharif", "color": "#5b2a86"},
]
AGRI_KEYS = [item["key"] for item in AGRI_COMBINATION_ITEMS]


def agri_year_label(year: int) -> str:
    """'2023-24' for the agricultural year starting in 2023."""
    return f"{int(year)}-{(int(year) + 1) % 100:02d}"


def agri_year_months(year: int, agri_seasons: Mapping[str, list[int]]) -> dict[str, list[str]]:
    """Month labels of each season of agricultural year `year`, in calendar order from its first month."""
    start = next(iter(agri_seasons.values()))[0]
    out: dict[str, list[str]] = {name: [] for name in agri_seasons}
    for offset in range(12):
        month = (start - 1 + offset) % 12 + 1
        label = f"{int(year) + (start - 1 + offset) // 12}-{month:02d}"
        for name, months in agri_seasons.items():
            if month in months:
                out[name].append(label)
    return out


def agri_years(first_year: int, last_year: int, agri_seasons: Mapping[str, list[int]], last_label: str) -> list[int]:
    """Agricultural years whose 12 months fall inside first_year..last_year and have all ended by last_label."""
    years = []
    for year in range(int(first_year), int(last_year) + 1):
        labels = [label for months in agri_year_months(year, agri_seasons).values() for label in months]
        if labels and max(labels) <= last_label and int(max(labels)[:4]) <= int(last_year):
            years.append(year)
    return years


def agri_combination(season_classes: Mapping[str, np.ndarray]) -> np.ndarray:
    """Combination code (sum of the bits of vegetated seasons), CLASS_NODATA where no season was observed."""
    shape = next(iter(season_classes.values())).shape
    code = np.zeros(shape, np.uint8)
    known = np.zeros(shape, bool)
    for name, classes in season_classes.items():
        known |= classes != CLASS_NODATA
        code |= np.where(classes == CLASS_VEG, AGRI_SEASON_BITS[name], 0).astype(np.uint8)
    return np.where(known, code, CLASS_NODATA).astype(np.uint8)


def agri_class_areas(categories: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> dict[str, float]:
    """km² per season combination plus no data; NOT_CROPLAND cells are not counted."""
    areas = {item["key"]: round(_area(categories == item["value"], mask, row_area), 4) for item in AGRI_COMBINATION_ITEMS}
    areas[NO_DATA_KEY] = round(_area(categories == CLASS_NODATA, mask, row_area), 4)
    return areas


def agri_statistics(areas: Mapping[str, float]) -> dict:
    """Cropland totals, per-season cropped area and the cropping-intensity index (100-300 %)."""
    by_value = {item["value"]: float(areas.get(item["key"]) or 0) for item in AGRI_COMBINATION_ITEMS}
    cropland = sum(by_value.values()) + float(areas.get(NO_DATA_KEY) or 0)
    seasons = lambda value: bin(value).count("1")
    cropped = sum(area for value, area in by_value.items() if value)
    multi = sum(area for value, area in by_value.items() if seasons(value) >= 2)
    gross = sum(seasons(value) * area for value, area in by_value.items())
    out = {
        "cropland_km2": round(cropland, 4),
        "cropped_km2": round(cropped, 4),
        "cropped_pct": _share(cropped, cropland),
        "multi_season_km2": round(multi, 4),
        "multi_season_pct": _share(multi, cropland),
        "fallow_km2": round(by_value[0], 4),
        "fallow_pct": _share(by_value[0], cropland),
        "no_data_pct": _share(float(areas.get(NO_DATA_KEY) or 0), cropland),
        # gross / net cropped area: 100 (every cropped cell in one season) to 300 (all three)
        "cropping_intensity_pct": round(100 * gross / cropped, 1) if cropped else None,
    }
    for name, bit in AGRI_SEASON_BITS.items():
        area = sum(value_area for value, value_area in by_value.items() if value & bit)
        out[f"{name}_km2"] = round(area, 4)
        out[f"{name}_pct"] = _share(area, cropland)
    return out


def compute_agri_crop_intensity(agri_by_year: Mapping[int, np.ndarray | None],
                                land_cover_by_year: Mapping[int, np.ndarray],
                                crops_code: int, mask: np.ndarray, row_area: np.ndarray, *,
                                agri_seasons: Mapping[str, list[int]],
                                write_raster: Callable[[int, int, np.ndarray], None] | None = None) -> dict:
    """Per-agricultural-year season-combination statistics on cropland.

    `agri_by_year` maps the starting calendar year of each agricultural year to its combination array
    (agri_combination; None for a year without data). The crop mask is the land cover of that starting year,
    or the latest earlier map (Kharif, the first season, falls in the starting year).
    """
    mask = mask.astype(bool)
    lulc_years = sorted(int(y) for y in land_cover_by_year)
    annual = []
    for year in sorted(int(y) for y in agri_by_year):
        combination = agri_by_year[year]
        mask_year = mask_year_for(year, lulc_years)
        row: dict = {"year": year, "label": agri_year_label(year), "mask_year": mask_year,
                     "mask_fallback": mask_year is not None and mask_year != year}
        if combination is None or mask_year is None:
            row.update({key: None for key in (*AGRI_KEYS, NO_DATA_KEY)})
            row["status_reason"] = ("No vegetation data for this agricultural year." if combination is None
                                    else "No land-cover map on or before this year.")
            annual.append(row)
            continue
        crop = crop_intensity_array(combination, land_cover_by_year[mask_year], crops_code, mask)
        if write_raster is not None:
            write_raster(year, mask_year, crop)
        areas = agri_class_areas(crop, mask, row_area)
        row.update(areas)
        row.update(agri_statistics(areas))
        annual.append(row)

    charted = [row for row in annual if row.get("cropland_km2") is not None]
    own_mask = [row for row in charted if not row["mask_fallback"]]
    summary: dict = {"crops_class": int(crops_code), "has_cropland": any(row["cropland_km2"] > 0 for row in charted),
                     "fallback_years": [row["year"] for row in charted if row["mask_fallback"]],
                     "land_cover_years": lulc_years,
                     "seasons": {name: list(months) for name, months in agri_seasons.items()}}
    if charted:
        latest = charted[-1]
        summary.update({"map_year": latest["year"], "map_label": latest["label"],
                        "map_mask_year": latest["mask_year"], "map_mask_fallback": latest["mask_fallback"]})
        summary.update({key: value for key, value in latest.items()
                        if key.endswith(("_km2", "_pct")) and key not in (*AGRI_KEYS, NO_DATA_KEY)})
        dominant = max(AGRI_COMBINATION_ITEMS[1:], key=lambda item: latest[item["key"]] or 0)
        if latest[dominant["key"]]:
            summary["dominant"] = {"key": dominant["key"], "label": dominant["label"],
                                   "km2": latest[dominant["key"]], "pct": _share(latest[dominant["key"]], latest["cropland_km2"])}
    if len(own_mask) >= 2:
        first, last = own_mask[0], own_mask[-1]
        summary["change"] = {
            "start_year": first["year"], "end_year": last["year"],
            "start_label": first["label"], "end_label": last["label"],
            "start_cropland_km2": first["cropland_km2"],
            **{key: round(last[key] - first[key], 4)
               for key in ("cropland_km2", "cropped_km2", "multi_season_km2", "kharif_km2", "rabi_km2", "zaid_km2")},
        }
    return {"version": AGRI_VERSION, "not_cropland_value": NOT_CROPLAND, "no_data_value": CLASS_NODATA,
            "annual": annual, "summary": summary}


def agri_crop_layer(categories: np.ndarray, title: str = "Crop Season Combinations"):
    """RGBA + legend for an agricultural-season crop raster; NOT_CROPLAND and no data stay transparent."""
    rgba = np.zeros(categories.shape + (4,), np.uint8)
    items = []
    for item in AGRI_COMBINATION_ITEMS:
        rgba[categories == item["value"]] = (*(int(item["color"][i:i + 2], 16) for i in (1, 3, 5)), 255)
        items.append({"label": item["label"], "color": item["color"]})
    items += [{"label": "No data", "color": None},
              {"label": "Not cropland: basemap shown", "color": None, "lineStyle": "hollow"}]
    return rgba, {"title": title, "type": "classes", "items": items}
