"""Change in crop pattern between the first and last agricultural year of an analysis (report section 5.4).

Reads the saved "crop seasons in which cropland was green" rasters (crop_results.agri_raster_path: bits 1 Kharif,
2 Rabi, 4 Zaid, 0 no crop, NOT_CROPLAND not cropland, CLASS_NODATA no data or outside the area) of two years and
compares them pixel by pixel. Only pixels that are cropland with valid data in both years are compared; every
area below is measured on those pixels with the same row-area weighting as the crop statistics.

    crops per year   number of green seasons (0-3)
    change           last year - first year
    season shift     same number of crops in both years, different seasons

The comparison and its maps are saved next to the crop rasters, keyed by the two rasters, so the report and the
map endpoint only read them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Mapping

import numpy as np

from .core import CLASS_NODATA
from .crop_intensity import AGRI_SEASON_BITS, NOT_CROPLAND, agri_year_label

CROP_CHANGE_VERSION = "crop-change-v2"
HA_PER_KM2 = 100.0

# Codes of the saved change maps. NOT_CROPLAND (not cropland in at least one year) and CLASS_NODATA (outside the
# area) stay transparent, so the basemap shows through.
NO_CHANGE, MORE, FEWER, SHIFT = 0, 1, 2, 3            # change map
NEITHER, GAINED, LOST, BOTH = 0, 1, 2, 3              # per-season maps
NO_DATA = 253                                         # cropland in both years, no data in one or both

# Report colours: teal more / gained, brown fewer / lost, purple season shift, greys unchanged.
TEAL, BROWN, PURPLE, LIGHT_GREY, DARK_GREY, NO_DATA_COLOR = "#1b9e9a", "#9c5b22", "#7b4fa6", "#d9d9d9", "#6b6b6b", "#111111"
CHANGE_ITEMS = [
    {"value": MORE, "label": "More crops per year", "color": TEAL},
    {"value": FEWER, "label": "Fewer crops per year", "color": BROWN},
    {"value": SHIFT, "label": "Same number of crops, different seasons", "color": PURPLE},
    {"value": NO_CHANGE, "label": "No change", "color": LIGHT_GREY},
]
SEASON_ITEMS = [
    {"value": GAINED, "label": "Gained (green in last year only)", "color": TEAL},
    {"value": LOST, "label": "Lost (green in first year only)", "color": BROWN},
    {"value": BOTH, "label": "Green in both years", "color": DARK_GREY},
    {"value": NEITHER, "label": "Green in neither year", "color": LIGHT_GREY},
]
NO_DATA_ITEM = {"label": "No data in one or both years (cropland)", "color": NO_DATA_COLOR}
NOT_CROPLAND_ITEM = {"label": "Not cropland in both years: basemap shown", "color": None, "lineStyle": "hollow"}

# Seasons in the order of the agricultural year's calendar text (Rabi, Zaid, Kharif), as in the report legends.
SEASON_ORDER = ("rabi", "zaid", "kharif")
SEASON_LABELS = {"kharif": "Kharif", "rabi": "Rabi", "zaid": "Zaid"}
CROP_COUNT_LABELS = {0: "no crop", 1: "single crop", 2: "double crop", 3: "triple crop"}
MAIN_TRANSITIONS = [(0, 1), (1, 2), (2, 3), (1, 0), (2, 1), (3, 2)]

ZONE_NAMES = [["north-west", "north", "north-east"], ["west", "centre", "east"], ["south-west", "south", "south-east"]]
# A part of the area "concentrates" change when its share of the changed cropland exceeds its share of the
# compared cropland by at least this many percentage points.
CONCENTRATION_MARGIN_PCT = 10.0
# Rainfall is offered as a possible cause only when the two agricultural years differ by at least this much.
RAINFALL_DIFFERENCE_PCT = 20.0


def crop_count(categories: np.ndarray) -> np.ndarray:
    """Number of green seasons (0-3) of season-combination codes 0-7."""
    codes = categories.astype(np.uint8) & 7
    return ((codes & 1) + ((codes >> 1) & 1) + ((codes >> 2) & 1)).astype(np.uint8)


def _area_km2(selected: np.ndarray, row_area: np.ndarray) -> float:
    return float(selected.sum(axis=1, dtype=np.float64) @ row_area)


def round_to_total(values: list[float], digits: int) -> list[float]:
    """Round values so the rounded parts add up exactly to the rounded total (largest-remainder rounding)."""
    scale = 10 ** digits
    total = round(sum(values) * scale)
    floors = [int(np.floor(value * scale)) for value in values]
    order = sorted(range(len(values)), key=lambda i: values[i] * scale - floors[i], reverse=True)
    for i in order[:max(0, total - sum(floors))]:
        floors[i] += 1
    return [value / scale for value in floors]


def compare_years(first: np.ndarray, last: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> dict:
    """Pixel comparison of two season-combination rasters on one grid.

    Returns the change and per-season arrays (codes above) and their areas in km² (unrounded).
    """
    if first.shape != last.shape or first.shape != mask.shape:
        raise ValueError(f"Crop rasters {first.shape} / {last.shape} and the area mask {mask.shape} differ.")
    mask = mask.astype(bool)
    valid = lambda array: (array <= 7)
    cropland = lambda array: valid(array) | (array == CLASS_NODATA)     # inside the mask: no data is cropland
    compared = mask & valid(first) & valid(last)
    either = mask & (cropland(first) | cropland(last))
    both_cropland = mask & cropland(first) & cropland(last)
    no_data = both_cropland & ~compared
    one_year_only = either & ~both_cropland

    n0, n1 = crop_count(first), crop_count(last)
    same_seasons = (first & 7) == (last & 7)
    change = np.full(first.shape, NOT_CROPLAND, np.uint8)
    change[~mask] = CLASS_NODATA
    change[no_data] = NO_DATA
    change[compared & (n1 > n0)] = MORE
    change[compared & (n1 < n0)] = FEWER
    change[compared & (n1 == n0) & ~same_seasons] = SHIFT
    change[compared & same_seasons] = NO_CHANGE

    seasons = {}
    for name in SEASON_ORDER:
        bit = AGRI_SEASON_BITS[name]
        was, now = (first & bit) > 0, (last & bit) > 0
        array = np.full(first.shape, NOT_CROPLAND, np.uint8)
        array[~mask] = CLASS_NODATA
        array[no_data] = NO_DATA
        array[compared & ~was & ~now] = NEITHER
        array[compared & ~was & now] = GAINED
        array[compared & was & ~now] = LOST
        array[compared & was & now] = BOTH
        seasons[name] = array

    transitions = {}
    for a in range(4):
        for b in range(4):
            if a != b:
                transitions[(a, b)] = _area_km2(compared & (n0 == a) & (n1 == b), row_area)
    areas = {
        "compared_km2": _area_km2(compared, row_area),
        "cropland_either_km2": _area_km2(either, row_area),
        "one_year_only_km2": _area_km2(one_year_only, row_area),
        "no_data_km2": _area_km2(no_data, row_area),
        "more_km2": _area_km2(change == MORE, row_area),
        "fewer_km2": _area_km2(change == FEWER, row_area),
        "shift_km2": _area_km2(change == SHIFT, row_area),
        "no_change_km2": _area_km2(change == NO_CHANGE, row_area),
        "transitions": transitions,
        "seasons": {name: {"gained_km2": _area_km2(array == GAINED, row_area),
                           "lost_km2": _area_km2(array == LOST, row_area)} for name, array in seasons.items()},
    }
    return {"change": change, "seasons": seasons, "areas": areas, "mask": mask}


def _zones(change: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> list[dict]:
    """Changed and compared cropland in each ninth of the area's extent (3 x 3 by rows and columns)."""
    rows, cols = np.nonzero(mask)
    if not rows.size:
        return []
    r_edges = np.linspace(rows.min(), rows.max() + 1, 4).round().astype(int)
    c_edges = np.linspace(cols.min(), cols.max() + 1, 4).round().astype(int)
    compared = change <= SHIFT
    changed = (change == MORE) | (change == FEWER) | (change == SHIFT)
    zones = []
    for i in range(3):
        for j in range(3):
            window = (slice(r_edges[i], r_edges[i + 1]), slice(c_edges[j], c_edges[j + 1]))
            area = row_area[r_edges[i]:r_edges[i + 1]]
            zones.append({"name": ZONE_NAMES[i][j],
                          "changed_km2": _area_km2(changed[window], area),
                          "compared_km2": _area_km2(compared[window], area)})
    return zones


def _concentration(zones: list[dict]) -> dict | None:
    changed = sum(zone["changed_km2"] for zone in zones)
    compared = sum(zone["compared_km2"] for zone in zones)
    if not changed or not compared:
        return None
    top = max(zones, key=lambda zone: zone["changed_km2"])
    changed_pct = 100 * top["changed_km2"] / changed
    compared_pct = 100 * top["compared_km2"] / compared
    return {"zone": top["name"], "changed_share_pct": round(changed_pct, 1), "cropland_share_pct": round(compared_pct, 1),
            "changed_rate_pct": round(100 * top["changed_km2"] / top["compared_km2"], 1) if top["compared_km2"] else None,
            "concentrated": changed_pct - compared_pct >= CONCENTRATION_MARGIN_PCT}


def summarise(areas: Mapping, first_year: int, last_year: int, zones: list[dict]) -> dict:
    """Report numbers in hectares, rounded so every breakdown adds up to its stated total."""
    compared_ha = areas["compared_km2"] * HA_PER_KM2
    digits = 1 if compared_ha < 10_000 else 0
    pct = lambda part: 100 * part / areas["compared_km2"] if areas["compared_km2"] else 0.0

    groups = ["more", "fewer", "shift", "no_change"]
    group_ha = round_to_total([areas[f"{key}_km2"] * HA_PER_KM2 for key in groups], digits)
    group_pct = round_to_total([pct(areas[f"{key}_km2"]) for key in groups], 1)

    present = {pair: km2 for pair, km2 in areas["transitions"].items() if km2 > 0}
    rows = [{"from": a, "to": b, "main": True} for a, b in MAIN_TRANSITIONS]
    rows += [{"from": a, "to": b, "main": False} for (a, b) in sorted(present) if (a, b) not in MAIN_TRANSITIONS]
    km2 = [areas["transitions"][(row["from"], row["to"])] for row in rows]
    rows += [{"kind": "shift"}, {"kind": "no_change"}]
    km2 += [areas["shift_km2"], areas["no_change_km2"]]
    for row, ha, share in zip(rows, round_to_total([value * HA_PER_KM2 for value in km2], digits),
                              round_to_total([pct(value) for value in km2], 1)):
        row.update(ha=ha, pct=share)
        if "from" in row:
            row["label"] = f"{CROP_COUNT_LABELS[row['from']].capitalize()} to {CROP_COUNT_LABELS[row['to']]}"
            row["kind"] = "more" if row["to"] > row["from"] else "fewer"
        else:
            row["label"] = ("Same number of crops, different seasons" if row["kind"] == "shift"
                            else "No change (same seasons)")

    seasons = []
    for name in SEASON_ORDER:
        gained, lost = (areas["seasons"][name][key] * HA_PER_KM2 for key in ("gained_km2", "lost_km2"))
        gained_r, lost_r = round(gained, digits), round(lost, digits)
        seasons.append({"season": name, "label": SEASON_LABELS[name], "gained_ha": gained_r, "lost_ha": lost_r,
                        "net_ha": round(gained_r - lost_r, digits)})
    driver = max(seasons, key=lambda row: (abs(row["net_ha"]), row["gained_ha"] + row["lost_ha"]))
    net_total = sum(abs(row["net_ha"]) for row in seasons)

    excluded_ha = round_to_total([areas["one_year_only_km2"] * HA_PER_KM2, areas["no_data_km2"] * HA_PER_KM2], digits)
    return {
        "first_year": first_year, "last_year": last_year,
        "first_label": agri_year_label(first_year), "last_label": agri_year_label(last_year),
        "digits": digits,
        "compared_ha": round(sum(group_ha), digits),
        "excluded_ha": round(sum(excluded_ha), digits),
        "excluded_one_year_only_ha": excluded_ha[0], "excluded_no_data_ha": excluded_ha[1],
        "cropland_either_ha": round(sum(group_ha) + sum(excluded_ha), digits),
        **{f"{key}_ha": ha for key, ha in zip(groups, group_ha)},
        **{f"{key}_pct": share for key, share in zip(groups, group_pct)},
        "transitions": rows,
        "seasons": seasons,
        "driver": {"season": driver["season"], "label": driver["label"], "net_ha": driver["net_ha"],
                   "share_of_net_pct": round(100 * abs(driver["net_ha"]) / net_total, 1) if net_total else None}
                  if driver["gained_ha"] or driver["lost_ha"] else None,
        "concentration": _concentration(zones),
    }


def rainfall_evidence(climate_monthly: list[dict] | None, first_year: int, last_year: int,
                      agri_seasons: Mapping[str, list[int]], net_crop_seasons_ha: float) -> dict | None:
    """Agricultural-year (June-May) rainfall of both years from the report's climate data, when all twelve months
    of both years are complete. `possible_cause` is True only when the years differ by RAINFALL_DIFFERENCE_PCT or
    more and the wetter year is the one with more crop seasons."""
    from .crop_intensity import agri_year_months
    by_month = {str(row.get("month"))[:7]: row for row in climate_monthly or []}
    totals = {}
    for year in (first_year, last_year):
        months = [label for labels in agri_year_months(year, agri_seasons).values() for label in labels]
        rows = [by_month.get(label) for label in months]
        if len(months) != 12 or any(row is None or row.get("is_partial") or
                                    not isinstance(row.get("precipitation_mm"), (int, float)) for row in rows):
            return None
        totals[year] = float(sum(row["precipitation_mm"] for row in rows))
    if not totals[first_year]:
        return None
    difference = 100 * (totals[last_year] - totals[first_year]) / totals[first_year]
    same_direction = (difference > 0 and net_crop_seasons_ha > 0) or (difference < 0 and net_crop_seasons_ha < 0)
    return {"first_mm": round(totals[first_year]), "last_mm": round(totals[last_year]),
            "difference_pct": round(difference, 1),
            "possible_cause": abs(difference) >= RAINFALL_DIFFERENCE_PCT and same_direction}


# --- saved results -------------------------------------------------------------------------------------------

def change_paths(rasters_dir: Path, first_year: int, last_year: int) -> dict[str, Path]:
    stem = f"crop_change_{int(first_year)}_{int(last_year)}"
    return {"summary": rasters_dir / f"{stem}.json", "change": rasters_dir / f"{stem}.tif",
            "priority": rasters_dir / f"{stem}_priority.tif",
            **{name: rasters_dir / f"{stem}_{name}.tif" for name in SEASON_ORDER}}


def _raster_key(paths: list[Path]) -> list:
    return [CROP_CHANGE_VERSION, *[[path.name, path.stat().st_mtime_ns, path.stat().st_size] for path in paths]]


def crop_change(S, grid, vegetation_id: str, area_id: str, geometry: dict, years: list[int],
                monthly: list[dict] | None = None) -> dict | None:
    """Saved comparison of the first and last of `years` (agricultural years with a crop map), built and saved
    first when missing or older than the rasters. None when fewer than two years or a raster is missing.
    `monthly` is the vegetation analysis's monthly rows (clear-sky observation counts for the checks)."""
    import rasterio
    from .analysis import prepare, write_tif
    from .crop_results import agri_raster_path
    years = sorted(int(year) for year in years)
    if len(years) < 2:
        return None
    first_year, last_year = years[0], years[-1]
    sources = [agri_raster_path(S, vegetation_id, area_id, year) for year in (first_year, last_year)]
    if not all(path.is_file() for path in sources):
        return None
    paths = change_paths(sources[0].parent, first_year, last_year)
    between = [year for year in years[1:-1] if agri_raster_path(S, vegetation_id, area_id, year).is_file()]
    key = _raster_key(sources + [agri_raster_path(S, vegetation_id, area_id, year) for year in between])
    try:
        saved = json.loads(paths["summary"].read_text(encoding="utf-8"))
        if saved.get("key") == key and all(paths[name].is_file() for name in ("change", "priority", *SEASON_ORDER)):
            return saved
    except (OSError, json.JSONDecodeError):
        pass

    ctx = prepare(S, grid, geometry)
    with rasterio.open(sources[0]) as a, rasterio.open(sources[1]) as b:
        first, last = a.read(1), b.read(1)
    result = compare_years(first, last, ctx.mask, ctx.row_area)
    zones = _zones(result["change"], ctx.mask, ctx.row_area)
    summary = {**summarise(result["areas"], first_year, last_year, zones), "key": key,
               "version": CROP_CHANGE_VERSION}
    rules = rule_array(first, last, result["change"])
    decisions, priority_map = decision_summary(rules, ctx.mask, ctx.row_area, summary["digits"], ctx.transform, ctx.crs)
    zaid_gained = result["seasons"]["zaid"] == GAINED
    intermediate = {}
    for year in between:
        with rasterio.open(agri_raster_path(S, vegetation_id, area_id, year)) as source:
            intermediate[year] = source.read(1)
    summary["decisions"] = decisions
    summary["checks"] = {
        # both maps come from one vegetation analysis: one set of season months, NDVI threshold and imagery source
        "same_settings": True,
        "observations": observation_counts(monthly, [first_year, last_year], S.agri_seasons),
        "rainfall_normal": None,          # the report holds no long-term rainfall normal
        "zaid_intermediate": zaid_intermediate(zaid_gained, intermediate) if zaid_gained.any() else [],
        "field_visits": None,             # no field records are held
    }
    label = f"{agri_year_label(first_year)} to {agri_year_label(last_year)}"
    codes = (f"{NOT_CROPLAND} not cropland in at least one year, {NO_DATA} cropland with no data in one or both years, "
             f"{CLASS_NODATA} outside the area")
    write_tif(paths["change"], result["change"], ctx, CLASS_NODATA,
              f"Change in crops per year {label}: {NO_CHANGE} no change, {MORE} more, {FEWER} fewer, "
              f"{SHIFT} same number different seasons; {codes}")
    write_tif(paths["priority"], priority_map, ctx, CLASS_NODATA,
              f"Decision pattern {label}: " + ", ".join(f"{item['value']} {item['label']}" for item in RULE_ITEMS)
              + f"; {SMALL_PATCH} patch under {MIN_PATCH_HA} ha (off the map); {codes}")
    for name in SEASON_ORDER:
        write_tif(paths[name], result["seasons"][name], ctx, CLASS_NODATA,
                  f"{SEASON_LABELS[name]} green {label}: {NEITHER} neither year, {GAINED} gained, {LOST} lost, "
                  f"{BOTH} both years; {codes}")
    temporary = paths["summary"].with_suffix(".partial")
    temporary.write_text(json.dumps(summary), encoding="utf-8")
    os.replace(temporary, paths["summary"])
    return summary


def change_layer(categories: np.ndarray, map_name: str):
    """RGBA + legend of a saved change map ("change" or a season name); not cropland and outside stay clear."""
    items = (CHANGE_ITEMS if map_name == "change" else
             [{k: v for k, v in item.items() if k != "key"} for item in RULE_ITEMS] if map_name == "priority" else SEASON_ITEMS)
    rgba = np.zeros(categories.shape + (4,), np.uint8)
    hex_rgb = lambda color: tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    for item in items:
        rgba[categories == item["value"]] = (*hex_rgb(item["color"]), 255)
    rgba[categories == NO_DATA] = (*hex_rgb(NO_DATA_COLOR), 255)
    title = ("Change in crop pattern" if map_name == "change" else "Decision pattern" if map_name == "priority"
             else f"{SEASON_LABELS[map_name]} season")
    legend_items = [{"label": item["label"], "color": item["color"]} for item in items] + [NO_DATA_ITEM, NOT_CROPLAND_ITEM]
    return rgba, {"title": title, "type": "classes", "items": legend_items}


# --- decision rules (section 5.4 priorities) -----------------------------------------------------------------

# Rule codes of the saved priority map, assigned to each compared pixel in the order 3, 4, 2, 1, 5; the rest is
# "other change". SMALL_PATCH marks pixels of patches below MIN_PATCH_HA: left off the map only, still counted.
RULE_ZAID_GAINED, RULE_TO_THREE, RULE_KHARIF_TO_ZAID, RULE_LOST, RULE_NO_CHANGE, RULE_OTHER = 1, 2, 3, 4, 5, 6
SMALL_PATCH = 252
RULE_ORDER = (RULE_KHARIF_TO_ZAID, RULE_LOST, RULE_TO_THREE, RULE_ZAID_GAINED, RULE_NO_CHANGE)
ACTION_RULES = (RULE_ZAID_GAINED, RULE_TO_THREE, RULE_KHARIF_TO_ZAID, RULE_LOST)
RULE_ITEMS = [
    {"value": RULE_ZAID_GAINED, "key": "zaid_gained", "label": "Zaid gained", "color": "#1b9e9a"},
    {"value": RULE_TO_THREE, "key": "to_three", "label": "Rabi + Kharif became all three seasons", "color": "#e0701b"},
    {"value": RULE_KHARIF_TO_ZAID, "key": "kharif_to_zaid", "label": "Kharif lost and Zaid gained", "color": "#7b4fa6"},
    {"value": RULE_LOST, "key": "lost", "label": "Rabi or Kharif lost, no season gained", "color": "#9c5b22"},
    {"value": RULE_NO_CHANGE, "key": "no_change", "label": "No change", "color": "#d9d9d9"},
    {"value": RULE_OTHER, "key": "other", "label": "Other change", "color": "#f4e04d"},
]
MIN_PATCH_HA = 0.5
FIELD_PATCHES_MAX = 10
# Priority cut-offs (share of compared cropland) are the report's choice, stated in the report.
PRIORITY_HIGH_PCT, PRIORITY_MEDIUM_PCT = 20.0, 5.0


def rule_array(first: np.ndarray, last: np.ndarray, change: np.ndarray) -> np.ndarray:
    """Rule code of each compared pixel (codes above); not compared pixels keep the change map's code."""
    compared = change <= SHIFT
    had = lambda array, name: (array & AGRI_SEASON_BITS[name]) > 0
    gained = {name: ~had(first, name) & had(last, name) for name in SEASON_ORDER}
    lost = {name: had(first, name) & ~had(last, name) for name in SEASON_ORDER}
    candidates = {
        RULE_KHARIF_TO_ZAID: lost["kharif"] & gained["zaid"],
        RULE_LOST: (lost["rabi"] | lost["kharif"]) & ~(gained["rabi"] | gained["zaid"] | gained["kharif"]),
        RULE_TO_THREE: ((first & 7) == (AGRI_SEASON_BITS["rabi"] | AGRI_SEASON_BITS["kharif"])) & ((last & 7) == 7),
        RULE_ZAID_GAINED: gained["zaid"],
        RULE_NO_CHANGE: (first & 7) == (last & 7),
    }
    out = change.copy()
    left = compared.copy()
    for rule in RULE_ORDER:
        hit = left & candidates[rule]
        out[hit] = rule
        left &= ~hit
    out[left] = RULE_OTHER
    return out


def _patches(rules: np.ndarray, row_area: np.ndarray):
    """(label array, [(rule, label id, ha)]) of 8-connected patches of each rule."""
    from scipy import ndimage as ndi
    labels = np.zeros(rules.shape, np.int32)
    patches, offset = [], 0
    cell_ha = np.broadcast_to((row_area * HA_PER_KM2)[:, None], rules.shape)
    for item in RULE_ITEMS:
        rule_labels, count = ndi.label(rules == item["value"], structure=np.ones((3, 3), bool))
        if not count:
            continue
        areas = ndi.sum(cell_ha, rule_labels, range(1, count + 1))
        labels[rule_labels > 0] = rule_labels[rule_labels > 0] + offset
        patches += [(item["value"], offset + i + 1, float(area)) for i, area in enumerate(areas)]
        offset += count
    return labels, patches


def decision_summary(rules: np.ndarray, mask: np.ndarray, row_area: np.ndarray, digits: int, transform, crs) -> tuple[dict, np.ndarray]:
    """Rule areas (rounded to add up to the compared cropland), where each rule lies, the largest action patches
    for field visits, and the priority map with patches below MIN_PATCH_HA left off."""
    from pyproj import Transformer
    km2 = [_area_km2(rules == item["value"], row_area) for item in RULE_ITEMS]
    compared = sum(km2)
    ha = round_to_total([value * HA_PER_KM2 for value in km2], digits)
    pct = round_to_total([100 * value / compared if compared else 0.0 for value in km2], 1)
    rows = []
    for item, area_ha, share in zip(RULE_ITEMS, ha, pct):
        where = _where(rules == item["value"], mask, row_area)
        priority = (None if item["value"] in (RULE_NO_CHANGE, RULE_OTHER) or not area_ha else
                    "High" if share > PRIORITY_HIGH_PCT else "Medium" if share >= PRIORITY_MEDIUM_PCT else "Low")
        rows.append({"rule": item["value"], "key": item["key"], "label": item["label"], "ha": area_ha, "pct": share,
                     "priority": priority, "where": where})

    labels, patches = _patches(rules, row_area)
    small = [patch_id for _, patch_id, area in patches if area < MIN_PATCH_HA]
    map_array = rules.copy()
    small_mask = np.isin(labels, small) if small else np.zeros(rules.shape, bool)
    map_array[small_mask] = SMALL_PATCH
    field = sorted([patch for patch in patches if patch[0] in ACTION_RULES and patch[2] >= MIN_PATCH_HA],
                   key=lambda patch: -patch[2])[:FIELD_PATCHES_MAX]
    to_lonlat = Transformer.from_crs(crs, 4326, always_xy=True)
    visits = []
    for n, (rule, patch_id, area) in enumerate(field, 1):
        r, c = np.nonzero(labels == patch_id)
        i = int(np.argmin((r - r.mean()) ** 2 + (c - c.mean()) ** 2))       # a cell inside the patch
        x, y = transform @ (int(c[i]) + 0.5, int(r[i]) + 0.5)
        lon, lat = to_lonlat.transform(x, y)
        visits.append({"n": n, "rule": rule, "label": RULE_ITEMS[rule - 1]["label"], "ha": round(area, 1),
                       "lon": round(float(lon), 5), "lat": round(float(lat), 5)})
    return {"rules": rows, "min_patch_ha": MIN_PATCH_HA,
            "small_patch_ha": round(_area_km2(small_mask, row_area) * HA_PER_KM2, digits),
            "patches": visits,
            "priority_cutoffs_pct": {"high_over": PRIORITY_HIGH_PCT, "medium_from": PRIORITY_MEDIUM_PCT}}, map_array


def _where(selected: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> dict | None:
    """The ninth of the area (3 x 3) holding most of `selected`, and its share."""
    rows, cols = np.nonzero(mask)
    total = _area_km2(selected, row_area)
    if not rows.size or not total:
        return None
    r_edges = np.linspace(rows.min(), rows.max() + 1, 4).round().astype(int)
    c_edges = np.linspace(cols.min(), cols.max() + 1, 4).round().astype(int)
    best = max(((ZONE_NAMES[i][j], _area_km2(selected[r_edges[i]:r_edges[i + 1], c_edges[j]:c_edges[j + 1]],
                                             row_area[r_edges[i]:r_edges[i + 1]]))
                for i in range(3) for j in range(3)), key=lambda zone: zone[1])
    return {"zone": best[0], "share_pct": round(100 * best[1] / total, 1)}


def observation_counts(monthly: list[dict] | None, years: list[int], agri_seasons: Mapping[str, list[int]]) -> dict | None:
    """Mean clear-sky observations per pixel in each crop season of each year (sum of the monthly means), from the
    vegetation analysis. None for a season with a month missing."""
    from .crop_intensity import agri_year_months
    if not monthly:
        return None
    def clear(row):
        """Mean clear-sky observations of a month: 0 when it had no imagery or no clear view, None when unknown."""
        if row is None:
            return None
        value = row.get("mean_valid_obs")
        if isinstance(value, (int, float)):
            return float(value)
        return 0.0 if not row.get("observed_pct") else None
    by_month = {row.get("month"): row for row in monthly}
    out = {}
    for year in years:
        seasons = {}
        for name, labels in agri_year_months(year, agri_seasons).items():
            values = [clear(by_month.get(label)) for label in labels]
            known = bool(values) and all(value is not None for value in values)
            seasons[name] = {"observations": round(sum(values), 1) if known else None,
                             "months": len(labels), "months_without": sum(1 for value in values if value == 0) if known else None}
        out[str(year)] = seasons
    return out


def zaid_intermediate(zaid_gained: np.ndarray, rasters: Mapping[int, np.ndarray]) -> list[dict]:
    """For each year between the two compared years: share of the Zaid-gain pixels (valid that year) green in Zaid."""
    out = []
    for year, array in sorted(rasters.items()):
        valid = zaid_gained & (array <= 7)
        if not valid.any():
            continue
        green = valid & ((array & AGRI_SEASON_BITS["zaid"]) > 0)
        out.append({"year": year, "label": agri_year_label(year),
                    "green_pct": round(100 * green.sum() / valid.sum(), 1),
                    "valid_pct": round(100 * valid.sum() / zaid_gained.sum(), 1)})
    return out
