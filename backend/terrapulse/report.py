"""Report-only assembly from persisted TerraPulse analysis results.

This module deliberately does not change any analytical product. It gives the
web report a stable, traceable shape and leaves unvalidated inference rules off.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import math
import statistics
import json
from pathlib import Path
import re
import sys
from typing import Any

import numpy as np


REPORT_SCHEMA_VERSION = "4"
REPORT_TEMPLATE_VERSION = "5"
PDF_TEMPLATE_VERSION = "28"
MODULES = ("area_profile", "terrain", "vegetation", "water", "groundwater", "climate")

EDITORIAL_TOLERANCES = {
    "coverage_percentage_points": 20,
    "minimum_matched_seasons": 4,
    "minimum_matched_wells": 3,
    "minimum_land_cover_change_pct": 2.0,
    "minimum_valid_observation_share": 50.0,
}

ELEMENT_REGISTER = {
    "C1": "E", "C2": "E", "C3": "M", "C4": "E", "C6": "E", "C7": "R", "C8": "R",
    "A2": "E", "A3": "M", "A4": "T", "A6": "E", "A9": "M", "A13": "R",
    "T4": "S", "T6": "E", "T7": "E", "T9": "S", "T11": "T", "T12": "E", "T13": "T",
    "L2": "R", "L4": "E", "L5": "E", "L7": "R", "L8": "S",
    "W3": "S", "W5": "R",
    "V2": "S", "V3": "T", "V5": "E", "V6": "S", "V7": "R",
    "S1": "S", "S2": "T", "S3": "E", "S4": "S", "S5": "R",
    "G1": "M", "G2": "E", "G4": "E", "G5": "T", "G7": "T", "G9": "T",
}


def local_playwright_chromium(default_executable: str) -> str | None:
    """Use the matching venv browser when Playwright has no explicit browser path."""
    if "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        return None
    executable = Path(default_executable)
    revision = next((parent for parent in executable.parents if re.fullmatch(r"chromium-\d+", parent.name)), None)
    if revision is None:
        return None
    local = Path(sys.prefix) / "playwright-browsers" / executable.relative_to(revision.parent)
    return str(local) if local.is_file() else None


CHAPTER_MARKERS = {
    "executive": "EXECUTIVE SUMMARY",
    **{f"ch-{number}": f"CHAPTER {number}" for number in range(1, 9)},
    "annex": "ANNEXES",
}


def validate_report_language(report: dict) -> list[str]:
    violations: list[str] = []
    serialized = json.dumps(report, ensure_ascii=False).casefold()
    prohibited = ("high", "critical", "severe", "vulnerable", "caused by")
    for phrase in prohibited:
        pattern = rf'(^|[^a-z]){re.escape(phrase)}([^a-z]|$)'
        if re.search(pattern, serialized):
            violations.append(f"Prohibited language: {phrase}")
    for priority in report.get("sector_priorities") or []:
        if not priority.get("rule_ids"):
            violations.append(f"Priority without rule ID: {priority.get('sector')}")
    return sorted(set(violations))


def chapter_page_numbers(page_texts, required_ids=None):
    numbers = {}
    for page_number, text in enumerate(page_texts, start=1):
        lines = {line.strip().casefold() for line in (text or "").splitlines()}
        for chapter_id, marker in CHAPTER_MARKERS.items():
            if chapter_id == "executive" and "contents" in lines:
                continue
            if chapter_id not in numbers and marker.casefold() in lines:
                numbers[chapter_id] = page_number
    missing = set(CHAPTER_MARKERS if required_ids is None else required_ids) - set(numbers)
    if missing:
        raise ValueError("Could not locate report chapter pages: " + ", ".join(sorted(missing)))
    return numbers


SLOPE_LAND_COVER_CLASSES = (
    "0–1%", "1–3%", "3–8%", "8–15%", "15–30%", ">30%",
)


def slope_landcover_area_matrix(land_cover, slope_percent, valid_mask, row_area_km2):
    """Area-weight a slope-by-land-cover cross-tab for one raster window."""
    land_cover = np.asarray(land_cover)
    slope_percent = np.asarray(slope_percent)
    valid_mask = np.asarray(valid_mask, dtype=bool)
    row_area_km2 = np.asarray(row_area_km2, dtype=np.float64)
    if land_cover.ndim != 2 or slope_percent.shape != land_cover.shape or valid_mask.shape != land_cover.shape:
        raise ValueError("Land-cover, slope and validity arrays must have matching 2D shapes.")
    if row_area_km2.shape != (land_cover.shape[0],) or not np.isfinite(row_area_km2).all() or np.any(row_area_km2 <= 0):
        raise ValueError("Row ground areas must be finite, positive and match the raster height.")

    valid = valid_mask & np.isfinite(slope_percent) & (slope_percent >= 0)
    thresholds = (1, 3, 8, 15, 30)
    areas = np.zeros((9, len(SLOPE_LAND_COVER_CLASSES)), dtype=np.float64)
    pixels = np.zeros(areas.shape, dtype=np.int64)
    for code in range(1, 10):
        land_mask = valid & (land_cover == code)
        if not land_mask.any():
            continue
        pixels_by_slope = [
            land_mask & (slope_percent < thresholds[0]),
            *(land_mask & (slope_percent >= lower) & (slope_percent < upper)
              for lower, upper in zip(thresholds[:-1], thresholds[1:])),
            land_mask & (slope_percent >= thresholds[-1]),
        ]
        for index, selected in enumerate(pixels_by_slope):
            pixels[code - 1, index] = int(selected.sum())
            areas[code - 1, index] = float(selected.sum(axis=1, dtype=np.int64) @ row_area_km2)
    return areas, pixels


def _state(status: str | None, result: dict | None, selected: bool = True) -> str:
    if not selected:
        return "not_selected"
    if status in ("queued", "running"):
        return "pending"
    if status in ("failed", "interrupted", "cancelled"):
        return "failed"
    if status == "completed":
        return "completed" if result is not None else "incomplete"
    return "not_assessed"


def _metric(value: Any, unit: str | None, source: str, method: str,
            period: Any = None, coverage: Any = None) -> dict:
    return {"value": value, "unit": unit, "source": source, "method": method,
            "period": period, "spatial_coverage": coverage}


def _module(name: str, status: str, analysis_id: str | None = None,
            source: dict | None = None, metrics: dict | None = None,
            coverage: dict | None = None, reason: str | None = None) -> dict:
    return {"status": status, "analysis_id": analysis_id, "source": source or {},
            "metrics": metrics or {}, "coverage": coverage or {}, "reason": reason}


def _pick_source(result: dict, meta: dict | None = None) -> dict:
    return result.get("source") or (meta or {}).get("source") or {}


def _area_metrics(result: dict) -> dict:
    aoi = result.get("aoi") or {}
    annual = result.get("annual") or []
    years = result.get("years") or []
    transitions = result.get("transitions") or {}
    return {
        "aoi_area": _metric(aoi.get("area_km2"), "km²", "area_profile.result.json",
                            "AOI area from the saved area-profile result", years,
                            {"mapped_area_km2": aoi.get("area_km2")}),
        "annual_land_cover": _metric(annual, "km² and % of AOI", "area_profile.result.json",
                                      "Saved annual class-area summaries", years,
                                      {"mapped_years": years}),
        "land_cover_transitions": _metric(transitions, "km²", "area_profile.result.json",
                                           "Saved first-to-last classified-pixel transitions",
                                           result.get("transition_years"),
                                           {"mapped_pixel_pairs": transitions.get("mapped_pixel_pairs")}),
        "soil_profile": _metric(result.get("soil_profile"), "km² and % of AOI",
                                 "area_profile.result.json", "Polygon intersection area summary", years),
        "aquifer_profile": _metric(result.get("aquifer_profile"), "km² and % of AOI",
                                    "area_profile.result.json", "Polygon intersection area summary", years),
    }


def _series_metrics(result: dict, kind: str) -> dict:
    value_key = "vegetation_km2" if kind == "vegetation" else "water_km2"
    monthly = result.get("monthly") or []
    seasonal = result.get("seasonal") or []
    annual = result.get("annual") or []
    coverage = result.get("coverage") or {}
    return {
        "monthly_area": _metric(monthly, "km²", f"{kind}.result.json",
                                 "Saved monthly AOI area series", result.get("years"), coverage),
        "seasonal_area": _metric(seasonal, "km²", f"{kind}.result.json",
                                  "Saved seasonal AOI area series", result.get("years"), coverage),
        "annual_summary": _metric(annual, "km²", f"{kind}.result.json",
                                  "Saved annual AOI classification summary", result.get("years"), coverage),
        "available_months": _metric(sum(row.get(value_key) is not None for row in monthly), "months",
                                     f"{kind}.result.json", "Count of rows with an available area value",
                                     result.get("years"), coverage),
    }


def _terrain_metrics(result: dict, runoff: dict | None = None) -> dict:
    summary = result.get("summary") or {}
    source = result.get("source") or {}
    return {
        "summary": _metric(summary, None, "terrain.result.json",
                           "Saved terrain summary statistics and relative classes", None,
                           {"valid_aoi_pct": summary.get("valid_aoi_pct"),
                            "aoi_pixels": summary.get("aoi_pixels"),
                            "valid_aoi_pixels": summary.get("valid_aoi_pixels")}),
        "rasters": _metric(result.get("rasters") or {}, None, "terrain.result.json",
                           "References to saved GeoTIFF products; no report-time raster recomputation",
                           None, {"crs": source.get("crs"), "resolution_m": source.get("resolution_m"),
                                  "context_m": source.get("context_m")}),
        "runoff_network": _metric(runoff, "potential corridor features", "saved runoff GeoJSON",
                                   "Saved D8 potential runoff corridors; no report-time raster recomputation",
                                   None, {"processing_context_m": source.get("context_m")}) if runoff else
                          _metric(None, "potential corridor features", "saved runoff GeoJSON",
                                   "Not available for this batch"),
    }


def _groundwater_metrics(result: dict, geometry: dict, start_year: int, end_year: int) -> tuple[dict, dict]:
    from shapely.geometry import Point, shape

    aoi = shape(geometry)
    stations = result.get("stations") or []
    valid = [row for row in stations if row.get("station_status") == "active"
             and row.get("qc_status") == "qc_approved"
             and row.get("groundwater_mbgl") is not None]
    for row in stations:
        try:
            row["inside_aoi"] = bool(aoi.covers(Point(row["longitude"], row["latitude"])))
        except (KeyError, TypeError, ValueError):
            row["inside_aoi"] = False
    inside_stations = [row for row in stations if row.get("inside_aoi")]
    regional_stations = [row for row in stations if not row.get("inside_aoi")]
    regional = [row for row in valid if not row.get("inside_aoi")]
    monthly: dict[str, list[float]] = {}
    for row in regional:
        monthly.setdefault(row["month"], []).append(float(row["groundwater_mbgl"]))
    monthly_means = [{"month": month, "mean_depth_m_bgl": sum(values) / len(values),
                      "stations_used": len(values)} for month, values in sorted(monthly.items())]
    output = {
        "stations": stations,
        "monthly_regional_depth": monthly_means,
        "valid_station_months": len(valid),
        "station_count": len({row.get("station_id") for row in stations}),
        "inside_aoi_station_count": len({row.get("station_id") for row in inside_stations}),
        "regional_station_count": len({row.get("station_id") for row in regional_stations}),
        "regional_stations_with_valid_records": len({row.get("station_id") for row in regional}),
    }
    return output, {
        "regional_depth": _metric(monthly_means, "m bgl", "groundwater SQLite station records",
                                  "Arithmetic mean of QC-approved regional station depths per month; depth remains below ground",
                                  [start_year, end_year],
                                  {"stations": output["regional_station_count"], "inside_aoi_stations": output["inside_aoi_station_count"]}),
        "station_count": _metric(output["station_count"], "stations", "groundwater SQLite station records",
                                 "Distinct stations returned within the service query radius", [start_year, end_year]),
    }


def _references(results: dict[str, dict | None], climate: dict | None,
                groundwater: dict | None) -> list[dict]:
    found: dict[tuple[str, str | None], dict] = {}

    def add(value: Any) -> None:
        if isinstance(value, dict):
            name = value.get("name") or value.get("provider") or value.get("dataset")
            url = value.get("url")
            if isinstance(name, str) and name.strip():
                found[(name.strip(), url if isinstance(url, str) else None)] = {
                    "name": name.strip(), "url": url if isinstance(url, str) else None}

    def visit_sources(value: Any) -> None:
        if isinstance(value, dict):
            sources = value.get("sources")
            if isinstance(sources, list):
                for source in sources:
                    add(source)
            for key in ("soil_profile", "aquifer_profile", "soil_type_profile"):
                if key in value:
                    visit_sources(value[key])
            for key in ("categories", "principal_aquifers", "major_aquifers"):
                items = value.get(key)
                if isinstance(items, list):
                    for item in items:
                        visit_sources(item)

    for result in results.values():
        if result:
            add(result.get("source") or {})
            visit_sources(result)
    for source in ((climate or {}).get("sources") or {}).values():
        add(source)
    add((groundwater or {}).get("source") or {})
    return sorted(found.values(), key=lambda ref: (ref["name"].casefold(), ref["url"] or ""))


def _finding(rule_id: str, evidence_type: str, confidence: str, observation: str,
             interpretation: str, implication: str, decision_relevance: str,
             indicator: str, method: str) -> dict:
    return {
        "rule_id": rule_id,
        "evidence_type": evidence_type,
        "confidence": confidence,
        "indicator": indicator,
        "method": method,
        "observation": observation,
        "interpretation": interpretation,
        "implication": implication,
        "decision_relevance": decision_relevance,
    }


def _rule_findings(*, climate: dict | None, groundwater_data: dict,
                   area_result: dict, vegetation: dict, water: dict,
                   terrain_result: dict, groundwater: dict | None,
                   flags: list[dict]) -> list[dict]:
    findings: list[dict] = []
    climate = climate or {}
    summary = climate.get("summary") or {}
    annual_rain = [row for row in (climate.get("annual") or [])
                   if isinstance(row.get("precipitation_total_mm"), (int, float))]
    annual_rain = annual_rain[-10:] if len(annual_rain) >= 10 else annual_rain

    mean_rain = summary.get("annual_mean_mm")
    if isinstance(mean_rain, (int, float)):
        findings.append(_finding(
            "CLM-01", "reanalysis", "moderate",
            f"Mean annual rainfall is {mean_rain:.1f} mm across the complete-year period.",
            "This describes the gridded rainfall series and is not a gauge measurement.",
            "It provides context for seasonal storage and water planning.",
            "Use the result as a planning indicator and validate locally.",
            "Mean annual rainfall", "Average of complete annual rainfall totals",
        ))

    wettest_month = summary.get("wettest_month")
    wettest_mm = summary.get("wettest_month_mm")
    if wettest_month and isinstance(wettest_mm, (int, float)) and mean_rain:
        share = 100 * wettest_mm / mean_rain
        findings.append(_finding(
            "CLM-02", "reanalysis", "moderate",
            f"Rainfall is concentrated: {wettest_month} supplies about {share:.1f}% of the annual mean.",
            "This pattern may indicate seasonal reliance on a limited rainfall period.",
            "Seasonal capture and storage may warrant assessment.",
            "Consider seasonal timing in planning, with field validation.",
            "Wettest month rainfall share", "Wettest calendar month divided by mean annual rainfall",
        ))

    if len(annual_rain) >= 2:
        totals = [float(row["precipitation_total_mm"]) for row in annual_rain]
        mean = statistics.fmean(totals)
        cv = 100 * statistics.pstdev(totals) / mean if mean else 0
        confidence = "lower" if len(totals) < 10 else "moderate"
        variability = "variable" if cv >= 20 else "stable"
        findings.append(_finding(
            "CLM-03", "reanalysis", confidence,
            f"Annual Rainfall {variability} (coefficient of variation {cv:.1f}%).",
            "The period shows interannual differences; this is not a trend claim.",
            "Variable totals may affect seasonal planning.",
            "Consider annual variability in sensitivity checks; do not infer a trend.",
            "Interannual rainfall variability", "Coefficient of variation of complete annual totals",
        ))

    temperature_mean = summary.get("annual_mean_temperature_c")
    warmest = summary.get("warmest_month")
    coldest = summary.get("coldest_month")
    warmest_value = summary.get("warmest_month_c")
    coldest_value = summary.get("coldest_month_c")
    if isinstance(temperature_mean, (int, float)) and warmest and coldest:
        findings.append(_finding(
            "CLM-04", "reanalysis", "moderate",
            f"The annual mean temperature is {temperature_mean:.1f} °C; {warmest} is warmest "
            f"({warmest_value:.1f} °C) and {coldest} is coldest ({coldest_value:.1f} °C).",
            "These are descriptive calendar-period patterns.",
            "Temperature context may inform crop and heat planning.",
            "Use for general resilience planning and avoid endpoint warming claims.",
            "Temperature annual mean and monthly extrema",
            "Complete-year annual mean and calendar-month climatology",
        ))

    last_area = (area_result.get("annual") or [])[-1:] 
    if last_area:
        row = last_area[0]
        classes = sorted((item for item in (row.get("classes") or [])
                          if isinstance(item.get("area_km2"), (int, float))),
                         key=lambda item: float(item["area_km2"]), reverse=True)
        if classes:
            largest = classes[0]
            findings.append(_finding(
                "LUC-01", "observed", "moderate",
                f"{largest['name']} covers {largest['area_km2']:.2f} km² "
                f"({largest.get('share_of_aoi_percent', 0):.1f}% of the AOI) in {row['year']}.",
                "The mapped annual product identifies the largest represented class.",
                "It provides a baseline for land and ecosystem planning.",
                "Verify locally before assigning programme interventions.",
                "Largest land-cover class", "Saved first/last-year annual LULC class area",
            ))

    annual = area_result.get("annual") or []
    if len(annual) >= 2:
        first, last = annual[0], annual[-1]
        first_classes = {item.get("code"): item for item in (first.get("classes") or [])
                         if item.get("code") is not None}
        for item in (last.get("classes") or []):
            code = item.get("code")
            before = first_classes.get(code)
            if before is None:
                continue
            change = float(item.get("area_km2") or 0) - float(before.get("area_km2") or 0)
            aoi_area = float(area_result.get("aoi", {}).get("area_km2") or 0)
            share = 100 * abs(change) / aoi_area if aoi_area else 0
            minimum = max(EDITORIAL_TOLERANCES["minimum_land_cover_change_pct"],
                          5 * (aoi_area / 1000000 if False else 0))
            if share >= minimum:
                findings.append(_finding(
                    "LUC-02", "observed", "lower" if share < minimum * 1.5 else "moderate",
                    f"{item['name']} changed by {change:+.2f} km² between {first['year']} and {last['year']}.",
                    "The net class change is above the report minimum and may be spatially concentrated.",
                    "It may warrant land-use review in the affected location.",
                    "Assess spatial distribution before intervention.",
                    f"Net change: {item['name']}",
                    "Difference in saved annual class area from first to last complete year",
                ))

    vegetation_seasonal = vegetation.get("seasonal") or []
    usable_vegetation = [row for row in vegetation_seasonal
                         if isinstance(row.get("vegetation_km2"), (int, float))]
    if usable_vegetation:
        mean_area = statistics.fmean(float(row["vegetation_km2"]) for row in usable_vegetation)
        max_row = max(usable_vegetation, key=lambda row: float(row["vegetation_km2"]))
        findings.append(_finding(
            "VEG-01", "rule_based", "lower",
            f"Mean seasonal vegetation area is {mean_area:.2f} km²; the maximum is "
            f"{max_row['year']} {max_row['season']}.",
            "Vegetation area is relatively higher in the more extensively classified season.",
            "Seasonal patterns may indicate likely cropping periods.",
            "Confirm with land-cover and field evidence.",
            "Seasonal vegetation area", "Mean and maximum of saved seasonal NDVI-rule vegetation area",
        ))

    water_seasonal = water.get("seasonal") or []
    usable_water = [row for row in water_seasonal
                    if isinstance(row.get("water_km2"), (int, float))]
    if usable_water:
        mean_area = statistics.fmean(float(row["water_km2"]) for row in usable_water)
        wettest = max(usable_water, key=lambda row: float(row["water_km2"]))
        driest = min(usable_water, key=lambda row: float(row["water_km2"]))
        findings.append(_finding(
            "WAT-01", "rule_based", "lower",
            f"Mean seasonal surface-water area is {mean_area:.2f} km²; "
            f"{wettest['year']} {wettest['season']} is highest and "
            f"{driest['year']} {driest['season']} is lowest.",
            "The pattern describes classified water area, not a field-observed surface extent.",
            "Seasonal persistence may inform water-resource review.",
            "Cross-check the Dynamic World product and land-cover water class.",
            "Seasonal surface-water area", "Mean, maximum and minimum of saved seasonal water area",
        ))

    regional_count = groundwater_data.get("regional_station_count", 0)
    if regional_count:
        stations = [row for row in (groundwater or {}).get("stations", [])
                    if row.get("qc_status") == "qc_approved" and isinstance(row.get("distance_km"), (int, float))]
        distances = [float(row["distance_km"]) for row in stations]
        if distances:
            findings.append(_finding(
                "GWR-01", "regional", "n/a",
                f"{regional_count} groundwater wells are regional, with stations "
                f"{min(distances):.1f}–{max(distances):.1f} km from the AOI.",
                "These observations do not establish AOI-level groundwater conditions.",
                "They provide only regional context.",
                "Assess local wells before making groundwater interventions.",
                "Regional groundwater monitoring coverage",
                "Distinct QC-approved stations outside the AOI",
            ))

    terrain_summary = terrain_result.get("summary") or {}
    slope_classes = terrain_summary.get("slope_classes") or []
    if slope_classes:
        gentle = sum(float(row.get("area_km2") or 0) for row in slope_classes
                     if str(row.get("class", "")).strip().startswith(("0", "1", "2")))
        mapped = sum(float(row.get("area_km2") or 0) for row in slope_classes)
        if mapped:
            share = 100 * gentle / mapped
            findings.append(_finding(
                "TER-01", "terrain_model", "moderate",
                f"About {share:.1f}% of the mapped terrain area has gentle slope classes below 3%.",
                "Slope values describe the terrain model, not field-measured gradients.",
                "Gentle terrain may support particular land and water practices, but is not determinative.",
                "Validate slope-sensitive locations in the field.",
                "Mapped gentle-slope share", "Sum of saved low-slope class areas divided by mapped area",
            ))
    return findings


def _integrated_assessment(findings: list[dict]) -> list[dict]:
    by_rule = {finding["rule_id"]: finding for finding in findings}
    integrated: list[dict] = []
    if "CLM-02" in by_rule and "VEG-01" in by_rule:
        integrated.append({
            "combination": "Rainfall seasonality × vegetation seasonality",
            "what_data_show": "The climate and vegetation rules describe seasonal patterns, but the report has not established spatial co-occurrence.",
            "evidence_type": "Reanalysis × rule-based",
            "spatial_reference": "Whole-AOI comparison; no pixel overlap rule has fired",
            "confidence": "Lower",
            "rule_ids": ["CLM-02", "VEG-01"],
        })
    if "TER-01" in by_rule and "WAT-01" in by_rule:
        integrated.append({
            "combination": "Terrain slope × surface-water seasonality",
            "what_data_show": "Gentle terrain and classified seasonal water are both represented, but co-occurrence is not established spatially.",
            "evidence_type": "Terrain model × rule-based",
            "spatial_reference": "Whole-AOI summaries; no spatial overlap result",
            "confidence": "Lower",
            "rule_ids": ["TER-01", "WAT-01"],
        })
    return integrated


def _sector_priorities(findings: list[dict], groundwater_data: dict) -> list[dict]:
    by_rule = {finding["rule_id"]: finding for finding in findings}
    priorities: list[dict] = []

    if "VEG-01" in by_rule:
        priorities.append({
            "sector": "Agriculture",
            "issue_and_location": "Seasonal vegetation area across the AOI",
            "evidence": "VEG-01 · rule-based NDVI · saved seasonal period",
            "rule_ids": ["VEG-01"],
            "suggested_response": "Consider comparing cropping timing with the seasonal vegetation pattern.",
            "status": "Potential intervention requiring assessment",
            "validation": "Field verification and land-cover/cropping confirmation",
        })
    if "CLM-02" in by_rule:
        priorities.append({
            "sector": "Water resource management",
            "issue_and_location": "Concentration of rainfall in a limited calendar period",
            "evidence": "CLM-02 · reanalysis rainfall · complete-year period",
            "rule_ids": ["CLM-02"],
            "suggested_response": "Assess seasonal capture and storage capacity where rainfall concentration is relevant.",
            "status": "Potential intervention requiring assessment",
            "validation": "Local gauge data and storage feasibility assessment",
        })
    if "WAT-01" in by_rule:
        priorities.append({
            "sector": "Watershed development",
            "issue_and_location": "Seasonal surface-water area across the AOI",
            "evidence": "WAT-01 · rule-based surface-water product",
            "rule_ids": ["WAT-01"],
            "suggested_response": "Consider locating field checks in areas identified by the seasonal water pattern.",
            "status": "Potential intervention requiring assessment",
            "validation": "Field observation and land-cover water cross-check",
        })
    if "GWR-01" in by_rule and groundwater_data.get("regional_station_count", 0) > 0:
        priorities.append({
            "sector": "Groundwater management",
            "issue_and_location": "Regional groundwater monitoring outside the AOI",
            "evidence": "GWR-01 · regional India-WRIS stations",
            "rule_ids": ["GWR-01"],
            "suggested_response": "Assess local groundwater evidence before any AOI-level groundwater action.",
            "status": "Potential intervention requiring assessment",
            "validation": "Install or verify wells inside or immediately around the AOI",
        })
    if "TER-01" in by_rule:
        priorities.append({
            "sector": "Land and ecosystem management",
            "issue_and_location": "Terrain slope pattern across mapped AOI reaches",
            "evidence": "TER-01 · terrain model",
            "rule_ids": ["TER-01"],
            "suggested_response": "Consider slope-sensitive field checks for land and erosion management.",
            "status": "Potential intervention requiring assessment",
            "validation": "Field slope and erosion assessment",
        })
    return [row for row in priorities if row.get("rule_ids")]
def build_report(*, batch: dict, analyses: dict[str, dict], results: dict[str, dict | None],
                 geometry: dict, climate: dict | None, groundwater: dict | None,
                 runoff: dict | None = None,
                 climate_error: str | None = None, groundwater_error: str | None = None,
                 generated_at: str | None = None) -> dict:
    """Build a report object. `results` contains only completed saved module outputs."""
    start_year, end_year = int(batch["start_year"]), int(batch["end_year"])
    selected = set(batch.get("selected_analyses") or [])
    module_data: dict[str, dict] = {}

    for key, id_field in (("area_profile", "area_profile_id"), ("terrain", "terrain_id"),
                          ("vegetation", "vegetation_id"), ("water", "water_id")):
        row = analyses.get(key) or {}
        result = results.get(key)
        status = _state(row.get("status"), result, key in selected)
        if key in selected and row.get("status") is None and batch.get("status") in ("queued", "running"):
            status = "pending"
        reason = row.get("error") if status == "failed" else None
        metrics: dict = {}
        coverage: dict = {}
        source: dict = {}
        if result:
            source = _pick_source(result)
            module_data[key] = _module(key, status, row.get("id"), source, {}, {}, reason)
            module_data[key]["data"] = result
            if key == "area_profile":
                metrics = _area_metrics(result)
                coverage = {"years": result.get("years"), "aoi": result.get("aoi")}
            elif key == "terrain":
                metrics = _terrain_metrics(result, runoff)
                coverage = metrics["summary"]["spatial_coverage"] or {}
            else:
                metrics = _series_metrics(result, key)
                coverage = result.get("coverage") or {}
        module_data[key] = _module(key, status, row.get("id"), source, metrics, coverage, reason)
        if result:
            module_data[key]["data"] = {**result, "runoff": runoff,
                                         "runoff_id": batch.get("runoff_id") if runoff else None} if key == "terrain" else result

    climate_metrics: dict = {}
    climate_source = (climate or {}).get("sources") or {}
    has_climate_values = bool(climate and any(
        row.get("precipitation_mm") is not None or row.get("temperature_c") is not None
        for row in climate.get("monthly", [])))
    climate_status = ("completed" if has_climate_values else
                      "failed" if climate_error else "not_assessed")
    if climate:
        climate_metrics = {
            "monthly": _metric(climate.get("monthly"), "mm, °C, m³/m³", "Open-Meteo cached/query response",
                                "Provider monthly AOI aggregates; area weighted by AOI/cell overlap",
                                [climate.get("start_date"), climate.get("end_date")], climate.get("summary")),
            "annual": _metric(climate.get("annual"), "mm and °C", "Open-Meteo cached/query response",
                              "Provider annual aggregates; only complete years are candidates for baseline comparisons",
                              [start_year, end_year]),
            "soil_moisture": _metric(climate.get("soil_moisture"), "m³/m³", "Open-Meteo cached/query response",
                                     "Saved climate-service soil-moisture products by depth layer",
                                     [climate.get("start_date"), climate.get("end_date")]),
        }
    module_data["climate"] = _module("climate", climate_status, source=climate_source,
                                      metrics=climate_metrics,
                                      coverage=(climate or {}).get("summary") or {},
                                      reason=climate_error or (None if has_climate_values else "No climate values are available for this AOI and period."))
    module_data["climate"]["data"] = climate or {}
    module_data["climate"]["metrics"].update({
        "rainfall_monthly_climatology": _metric((climate or {}).get("monthly_climatology"), "mm/month",
            "Open-Meteo cached/query response", "Existing calendar-month rainfall distribution", [start_year, end_year]),
        "temperature_monthly_climatology": _metric((climate or {}).get("temperature_climatology"), "°C",
            "Open-Meteo cached/query response", "Existing calendar-month temperature distribution", [start_year, end_year]),
        "spatial_distribution": _metric((climate or {}).get("spatial_distribution"), "mm and °C",
            "Open-Meteo cached/query response", "Existing intersecting climate grid-cell summaries", [start_year, end_year]),
    })

    groundwater_data: dict = {}
    groundwater_metrics: dict = {}
    gw_status = ("not_selected" if "groundwater" not in selected else
                 "completed" if groundwater and any(
                     row.get("qc_status") == "qc_approved" and row.get("groundwater_mbgl") is not None
                     for row in groundwater.get("stations", [])) else
                 "failed" if groundwater_error else "not_assessed")
    if groundwater:
        groundwater_data, groundwater_metrics = _groundwater_metrics(
            groundwater, geometry, start_year, end_year)
    groundwater_data["analysis"] = groundwater or {}
    module_data["groundwater"] = _module(
        "groundwater", gw_status, source=(groundwater or {}).get("source"),
        metrics=groundwater_metrics,
        coverage={"station_count": groundwater_data.get("station_count", 0),
                  "inside_aoi_station_count": groundwater_data.get("inside_aoi_station_count", 0),
                  "regional_station_count": groundwater_data.get("regional_station_count", 0)},
        reason=groundwater_error or ("No QC-approved groundwater depth records are available for this period."
                                     if "groundwater" in selected and gw_status == "not_assessed" else None))
    module_data["groundwater"]["data"] = groundwater_data.get("analysis", {})

    flags: list[dict] = []
    not_assessed: list[dict] = []
    for name, module in module_data.items():
        if module["status"] != "completed":
            not_assessed.append({"module": name, "status": module["status"],
                                 "reason": module["reason"] or "Required module output is unavailable."})
        module["disposition"] = "E" if name in ("area_profile", "climate", "groundwater") else "S"
        module["placement"] = "main"
        module["insights"] = []
        module["confidence"] = ("n/a" if module["status"] != "completed"
                                else "moderate")
        module["data_quality_notes"] = []
    if module_data["climate"]["status"] == "completed":
        flags.append({"id": "coarse_climate_grid", "severity": "note", "modules": ["climate"],
                      "message": "Climate values are reanalysis estimates from grids coarser than most local landscape features."})
    if module_data["groundwater"]["status"] == "completed" and groundwater_data.get("regional_station_count", 0):
        flags.append({"id": "regional_wells", "severity": "caution", "modules": ["groundwater"],
                      "message": "Groundwater observations are from regional stations outside the AOI; they are not AOI-level measurements."})
    if module_data["terrain"]["status"] == "completed":
        flags.append({"id": "potential_terrain_classes", "severity": "note", "modules": ["terrain"],
                      "message": "Terrain accumulation and runoff products are potential, context-dependent model outputs."})
    if module_data["vegetation"]["status"] == "completed":
        flags.append({"id": "rule_based_vegetation", "severity": "note", "modules": ["vegetation"],
                      "message": "Vegetation area is based on configured NDVI rules and is not a validated land-cover map."})
    if module_data["water"]["status"] == "completed":
        flags.append({"id": "rule_based_surface_water", "severity": "note", "modules": ["water"],
                      "message": "Surface-water area is based on Dynamic World metrics and configured classification rules."})
    for name, result in (("vegetation", results.get("vegetation")), ("water", results.get("water"))):
        rows = (result or {}).get("monthly") or []
        affected = [row for row in rows if row.get("status") not in (None, "valid")]
        if affected:
            flags.append({"id": f"{name}_coverage_gaps", "severity": "caution", "modules": [name],
                          "periods": [row.get("month") for row in affected],
                          "message": f"{len(affected)} monthly {name} records are partial, unavailable, or otherwise not fully valid."})
    area_result = results.get("area_profile") or {}
    if any((year.get("unclassified_area_km2") or 0) > 0 for year in area_result.get("annual", [])):
        flags.append({"id": "land_cover_unclassified_area", "severity": "caution", "modules": ["area_profile"],
                      "message": "One or more annual land-cover outputs include unclassified area."})
    terrain_coverage = (results.get("terrain") or {}).get("summary") or {}
    if terrain_coverage.get("aoi_pixels") and terrain_coverage.get("valid_aoi_pixels") is not None and terrain_coverage["valid_aoi_pixels"] < terrain_coverage["aoi_pixels"]:
        flags.append({"id": "terrain_nodata", "severity": "caution", "modules": ["terrain"],
                      "message": "Terrain products contain NoData within the rasterized AOI."})
    if groundwater and any(row.get("qc_status") != "qc_approved" for row in groundwater.get("stations", [])):
        flags.append({"id": "groundwater_qc_exclusions", "severity": "caution", "modules": ["groundwater"],
                      "message": "Some station-month records are not QC-approved and are excluded from reported depth summaries."})

    transition_flows = (area_result.get("transitions") or {}).get("flows") or []
    persistence_flows = [row for row in transition_flows
                         if str(row.get("source")) == str(row.get("target"))]
    if persistence_flows:
        flags.append({"id": "DQ-01", "severity": "note", "modules": ["area_profile"],
                      "message": "Same-class land-cover transitions are persistence, not change."})
        for row in persistence_flows:
            row["disposition"] = "R"

    for name in ("vegetation", "water"):
        result = results.get(name) or {}
        monthly = result.get("monthly") or []
        compared = [row for row in monthly
                    if row.get("status") in (None, "valid")]
        if len(compared) < 2:
            first_share = last_share = None
        else:
            first_share = compared[0].get("observed_pct")
            last_share = compared[-1].get("observed_pct")
        if isinstance(first_share, (int, float)) and isinstance(last_share, (int, float)):
            if abs(float(first_share) - float(last_share)) > 20:
                flags.append({"id": "DQ-03", "severity": "caution", "modules": [name],
                              "message": f"{name.title()} change is withheld because endpoint coverage differs by more than 20 percentage points."})
        seasonal = result.get("seasonal") or []
        low_coverage = [row for row in seasonal
                        if isinstance(row.get("valid_share"), (int, float))
                        and float(row["valid_share"]) < EDITORIAL_TOLERANCES["minimum_valid_observation_share"]]
        if low_coverage:
            flags.append({"id": "DQ-04", "severity": "caution", "modules": [name],
                          "periods": [row.get("month") or f"{row.get('year')} {row.get('season')}"
                                      for row in low_coverage],
                          "message": f"{name.title()} seasonal statistics carry a coverage caveat below the 50% valid-observation threshold."})

    if groundwater_data.get("regional_station_count", 0) == 0 and groundwater_data.get("station_count", 0) > 0:
        flags.append({"id": "DQ-05", "severity": "note", "modules": ["groundwater"],
                      "message": "No groundwater station is inside the AOI; AOI-level groundwater findings remain regional."})

    matched_seasons = len({row.get("month") for row in (groundwater or {}).get("stations", [])
                           if row.get("qc_status") == "qc_approved" and row.get("groundwater_mbgl") is not None})
    matched_wells = len({row.get("station_id") for row in (groundwater or {}).get("stations", [])
                         if row.get("qc_status") == "qc_approved" and row.get("groundwater_mbgl") is not None})
    if matched_seasons > 0 and (matched_seasons < 4 or matched_wells < 3):
        flags.append({"id": "DQ-06", "severity": "caution", "modules": ["groundwater"],
                      "message": "Groundwater comparison is indicative because matched seasons or wells are below the configured minimum."})

    water_change = (results.get("water") or {}).get("change")
    water_classes = []
    for year_row in area_result.get("annual") or []:
        water_class = next((item for item in year_row.get("classes") or []
                            if str(item.get("name", "")).casefold() == "water"), None)
        if water_class:
            water_classes.append((year_row["year"], float(water_class.get("area_km2") or 0)))
    if isinstance(water_change, dict) and len(water_classes) >= 2:
        lc_change = water_classes[-1][1] - water_classes[0][1]
        product_change = water_change.get("change_km2")
        if isinstance(product_change, (int, float)) and (lc_change * float(product_change) < 0):
            flags.append({"id": "DQ-02", "severity": "caution", "modules": ["water", "area_profile"],
                          "message": "Surface-water change disagrees in direction with the land-cover water class; the statistic is withheld."})

    elevation_values = (terrain_result if False else {}).get("summary") or {}
    if isinstance(elevation_values, dict) and elevation_values.get("datum"):
        for flag_id in ("DQ-07",):
            flags.append({"id": flag_id, "severity": "caution", "modules": ["terrain"],
                          "message": "Elevation-derived percentages are removed; use elevation units only."})

    missing_sources = []
    for name, module in module_data.items():
        if module["status"] == "completed" and not module["source"]:
            missing_sources.append(name)
    if missing_sources:
        flags.append({"id": "DQ-08", "severity": "caution", "modules": missing_sources,
                      "message": "Required source metadata is empty; affected source blocks are omitted."})

    for name, result in (("vegetation", results.get("vegetation")),
                         ("water", results.get("water")),
                         ("area_profile", results.get("area_profile"))):
        if result is not None and result.get("map_unavailable"):
            flags.append({"id": "DQ-09", "severity": "caution", "modules": [name],
                          "message": "Map layer is unavailable and omitted without placeholder text."})

    for name, result in (("soil_profile", area_result.get("soil_profile")),
                         ("aquifer_profile", area_result.get("aquifer_profile")),
                         ("soil_type_profile", area_result.get("soil_type_profile"))):
        categories = (result or {}).get("categories") or []
        if len(categories) == 1:
            flags.append({"id": "DQ-10", "severity": "note", "modules": ["area_profile"],
                          "element": name,
                          "message": "A single-class composition is rendered as text instead of a figure."})

    dq11_modules: list[str] = []
    dq11_period: str | None = None
    for name, result in (("vegetation", results.get("vegetation")),
                         ("water", results.get("water"))):
        for row in (result or {}).get("monthly") or []:
            month = str(row.get("month") or "")
            if month.endswith("-12") and datetime.now(timezone.utc).year == int(month[:4]):
                if name not in dq11_modules:
                    dq11_modules.append(name)
                dq11_period = dq11_period or month
    # One DQ-11 flag covering every affected module, not one per module (P9).
    if dq11_modules:
        flags.append({"id": "DQ-11", "severity": "caution", "modules": dq11_modules,
                      "period": dq11_period,
                      "message": "Incomplete current-year December period is excluded from annual statistics."})

    climate_summary = (climate or {}).get("summary") or {}
    grid_resolution = (climate or {}).get("resolution_km")
    aoi_area_km2 = next((module_result.get("aoi", {}).get("area_km2") for module_result in
                         (results.get("area_profile"), results.get("vegetation"), results.get("water"))
                         if module_result and module_result.get("aoi", {}).get("area_km2") is not None), None)
    if isinstance(aoi_area_km2, (int, float)) and aoi_area_km2 < 1:
        flags.append({"id": "DQ-12", "severity": "caution", "modules": ["climate"],
                      "grid_resolution_km": grid_resolution,
                      "message": "AOI is under 1 km²; climate findings carry lower confidence due to reanalysis grid scale."})

    findings = _rule_findings(
        climate=climate, groundwater_data=groundwater_data,
        area_result=area_result, vegetation=results.get("vegetation") or {},
        water=results.get("water") or {}, terrain_result=results.get("terrain") or {},
        groundwater=groundwater, flags=flags,
    )

    # V1 does not infer cross-dataset relationships until the missing specification
    # defines a minimum paired-sample rule. The inputs remain available for chapters.
    insight_catalogue = [
        {"id": "climate_vegetation", "modules": ["climate", "vegetation"], "status": "not_assessed",
         "reason": "A defensible paired-period rule is pending the Logic and Data-Flag Specification."},
        {"id": "rain_soilmoisture_vegetation", "modules": ["climate", "vegetation"], "status": "not_assessed",
         "reason": "A defensible paired-period rule is pending the Logic and Data-Flag Specification."},
        {"id": "landcover_vegetation_water", "modules": ["area_profile", "vegetation", "water"], "status": "not_assessed",
         "reason": "Cross-product comparison criteria are pending specification validation."},
        {"id": "terrain_soil_accumulation", "modules": ["terrain", "area_profile"], "status": "not_assessed",
         "reason": "Spatial overlap calculation and minimum coverage criteria are pending specification validation."},
        {"id": "aquifer_groundwater", "modules": ["area_profile", "groundwater"], "status": "not_assessed",
                  "reason": "Groundwater stations are regional unless located inside the AOI; causal interpretation is not supported."},
    ]
    aoi_area_km2 = next((module_result.get("aoi", {}).get("area_km2") for module_result in
                         (results.get("area_profile"), results.get("vegetation"), results.get("water"))
                         if module_result and module_result.get("aoi", {}).get("area_km2") is not None), None)
    for finding in findings:
        rule_id = finding["rule_id"]
        for name, module in module_data.items():
            if ((rule_id.startswith("CLM") and name == "climate")
                    or (rule_id.startswith("LUC") and name == "area_profile")
                    or (rule_id.startswith("VEG") and name == "vegetation")
                    or (rule_id.startswith("WAT") and name == "water")
                    or (rule_id.startswith("GWR") and name == "groundwater")
                    or (rule_id.startswith("TER") and name == "terrain")
                    or (rule_id.startswith("SOL") and name == "area_profile")):
                module["insights"].append(finding)
                if finding["confidence"] == "lower":
                    module["confidence"] = "lower"
    integrated_assessment = _integrated_assessment(findings)
    sector_priorities = _sector_priorities(findings, groundwater_data)
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "template_version": REPORT_TEMPLATE_VERSION,
        "report_id": f"{batch['id']}:{REPORT_TEMPLATE_VERSION}",
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "aoi": {"geometry": geometry,
                "area_km2": aoi_area_km2,
                "administrative_areas": (results.get("area_profile") or {}).get("administrative_areas", []),
                "administrative_warnings": (results.get("area_profile") or {}).get("administrative_warnings", [])},
        "period": {"requested_start_year": start_year, "requested_end_year": end_year,
                   "complete_calendar_years": list(range(start_year, min(end_year, datetime.now(timezone.utc).year - 1) + 1))},
        "batch": {"id": batch["id"], "run_id": batch.get("run_id"), "status": batch.get("status"),
                  "selected_modules": sorted(selected)},
        "modules": module_data,
        "findings": findings,
        "integrated_assessment": integrated_assessment,
        "sector_priorities": sector_priorities,
        "insight_catalogue": insight_catalogue,
        "data_quality": {"flags": flags, "not_assessed": not_assessed,
                          "provisional_rules": ["Cross-dataset inference is disabled pending specification validation."]},
        "references": _references(results, climate, groundwater),
        "groundwater": {key: groundwater_data.get(key, 0) for key in (
            "station_count", "inside_aoi_station_count", "regional_station_count",
            "regional_stations_with_valid_records", "valid_station_months", "monthly_regional_depth",
        )},
        "cache": {"key": None, "hit": False},
            "editorial": {
                "element_register": ELEMENT_REGISTER,
                "disposition_summary": {
                    "essential": ["C1", "C2", "C4", "C6", "A2", "A6", "T6", "T7", "T12",
                                  "L4", "L5", "L8", "V5", "S3", "G2", "G4"],
                    "supporting": ["C9", "T4", "T9", "L8", "W3", "V2", "V6", "S1", "S4", "G3"],
                    "technical": ["A4", "T3", "T8", "T11", "T13", "V3", "V4", "S2", "G5", "G7", "G9"],
                    "removed": ["C7", "C8", "A13", "L2", "L7", "W5", "V7", "S5"],
                },
            },
    }
