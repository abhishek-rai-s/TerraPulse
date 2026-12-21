import numpy as np
import pytest

from terrapulse.core import CLASS_NODATA
from terrapulse.crop_intensity import (
    NOT_CROPLAND, compute_crop_intensity, crop_intensity_array, crop_intensity_layer, crops_class_code, mask_year_for,
    monthly_crop_green,
)
from terrapulse.report import annual_anomalies, build_report, crop_intensity_finding, water_cycle_timing

CROPS, TREES, FLOODED = 4, 2, 3
ND = CLASS_NODATA


def _grid():
    # 2 x 3 cells of 0.01 km² each (10 m x 10 m would be 0.0001; larger values keep the arithmetic readable)
    mask = np.ones((2, 3), bool)
    row_area = np.array([0.01, 0.01])
    return mask, row_area


def test_crops_code_is_read_from_the_class_lookup():
    assert crops_class_code([{"code": 7, "name": "Water"}, {"code": 11, "name": "Crops"}]) == 11
    assert crops_class_code() == CROPS          # area_profile.CLASS_NAMES
    with pytest.raises(ValueError):
        crops_class_code({1: "Water"})


def test_mask_year_falls_back_to_the_latest_land_cover_map():
    years = [2017, 2018, 2025]
    assert mask_year_for(2026, years) == 2025
    assert mask_year_for(2025, years) == 2025
    assert mask_year_for(2020, years) == 2018
    assert mask_year_for(2016, years) is None


def test_masking_keeps_only_crops_and_marks_other_cells_not_cropland():
    veg = np.array([[0, 2, 4], [ND, 3, 1]], np.uint8)
    lulc = np.array([[CROPS, CROPS, TREES], [CROPS, FLOODED, CROPS]], np.uint8)
    mask = np.array([[True, True, True], [True, True, False]])
    out = crop_intensity_array(veg, lulc, CROPS, mask)
    assert out.tolist() == [[0, 2, NOT_CROPLAND], [ND, NOT_CROPLAND, ND]]


def test_class_areas_fallback_and_not_cropland_exclusion():
    mask, row_area = _grid()
    veg_2025 = np.array([[0, 2, 4], [ND, 3, 1]], np.uint8)
    veg_2026 = np.array([[1, 1, 4], [2, 3, 0]], np.uint8)
    lulc_2025 = np.array([[CROPS, CROPS, TREES], [CROPS, FLOODED, CROPS]], np.uint8)
    written = {}
    result = compute_crop_intensity(
        {2025: veg_2025, 2026: veg_2026}, {2025: lulc_2025}, CROPS, mask, row_area,
        lulc_crops_km2={2025: 0.04},
        write_raster=lambda year, mask_year, array: written.setdefault(year, (mask_year, array.copy())),
    )
    rows = {row["year"]: row for row in result["annual"]}

    r25 = rows[2025]
    assert (r25["no_season_km2"], r25["single_season_km2"], r25["double_seasons_km2"]) == (0.01, 0.01, 0.01)
    assert r25["triple_seasons_km2"] == 0 and r25["all_year_km2"] == 0      # trees / flooded cells excluded
    assert r25["no_data_km2"] == 0.01                                        # cropland with no known season
    assert r25["cropland_km2"] == pytest.approx(0.04)
    assert r25["cropped_km2"] == pytest.approx(0.02)
    assert r25["multi_season_km2"] == pytest.approx(0.01)
    assert r25["fallow_km2"] == pytest.approx(0.01)
    assert r25["cropping_intensity_pct"] == pytest.approx(150.0)            # (1 + 2) seasons / 2 cells
    assert r25["mask_year"] == 2025 and not r25["mask_fallback"]

    # 2026 reuses the 2025 mask
    r26 = rows[2026]
    assert r26["mask_year"] == 2025 and r26["mask_fallback"]
    assert written[2026][0] == 2025
    assert written[2026][1].tolist() == [[1, 1, NOT_CROPLAND], [2, NOT_CROPLAND, 0]]
    assert r26["single_season_km2"] == pytest.approx(0.02)
    assert r26["cropland_km2"] == pytest.approx(0.04)
    assert result["summary"]["fallback_years"] == [2026]
    assert result["summary"]["map_year"] == 2026 and result["summary"]["map_mask_year"] == 2025

    # crop classes never exceed the vegetation classes, and they sum to cropland
    keys = ["no_season_km2", "single_season_km2", "double_seasons_km2", "triple_seasons_km2", "all_year_km2", "no_data_km2"]
    for row in rows.values():
        assert sum(row[key] for key in keys) == pytest.approx(row["cropland_km2"], abs=0.01)
        for key in keys:
            assert row[key] <= row["vegetation"][key] + 1e-9


def test_change_uses_years_with_their_own_mask_and_gaps_stay_empty():
    mask, row_area = _grid()
    veg = np.array([[2, 2, 2], [2, 2, 2]], np.uint8)
    lulc_2017 = np.array([[CROPS, TREES, TREES], [TREES, TREES, TREES]], np.uint8)
    lulc_2025 = np.array([[CROPS, CROPS, CROPS], [TREES, TREES, TREES]], np.uint8)
    result = compute_crop_intensity({2017: veg, 2018: None, 2025: veg, 2026: veg},
                                    {2017: lulc_2017, 2025: lulc_2025}, CROPS, mask, row_area)
    rows = {row["year"]: row for row in result["annual"]}
    assert rows[2018]["single_season_km2"] is None and rows[2018].get("cropland_km2") is None
    change = result["summary"]["change"]
    assert (change["start_year"], change["end_year"]) == (2017, 2025)
    assert change["cropland_km2"] == pytest.approx(0.02)
    assert change["multi_season_km2"] == pytest.approx(0.02)


def test_no_cropland_reports_no_finding():
    mask, row_area = _grid()
    veg = np.full((2, 3), 2, np.uint8)
    lulc = np.full((2, 3), TREES, np.uint8)
    result = compute_crop_intensity({2025: veg}, {2025: lulc}, CROPS, mask, row_area)
    assert result["summary"]["has_cropland"] is False
    assert crop_intensity_finding(result, []) is None


def test_finding_takes_the_lower_of_veg_and_luc_confidence():
    summary = {"has_cropland": True, "multi_season_pct": 42.4, "multi_season_km2": 3.21,
               "map_year": 2026, "map_mask_year": 2025, "map_mask_fallback": True}
    findings = [{"rule_id": "VEG-01", "confidence": "moderate", "confidence_reason": "VEG reason."},
                {"rule_id": "LUC-01", "confidence": "low", "confidence_reason": "LUC reason."}]
    finding = crop_intensity_finding({"summary": summary}, findings)
    assert finding["rule_id"] == "CRP-01" and finding["confidence"] == "low"
    assert "LUC-01: LUC reason." in finding["confidence_reason"]
    assert finding["observation"].startswith("42% of cropland (3.21 km²) was green in two or more seasons in 2026")


def test_crop_layer_hides_not_cropland_and_adds_legend_item():
    rgba, legend = crop_intensity_layer(np.array([[0, 4, NOT_CROPLAND, ND]], np.uint8))
    assert rgba[0, 0, 3] == 255 and rgba[0, 1, 3] == 255
    assert rgba[0, 2, 3] == 0 and rgba[0, 3, 3] == 0
    assert legend["items"][-1]["label"].startswith("Not cropland")


def test_build_report_inserts_crp_after_veg():
    batch = {"id": "b1", "start_year": 2025, "end_year": 2026, "selected_analyses": ["vegetation"], "status": "completed"}
    vegetation = {"seasonal": [{"year": 2025, "season": "PM", "vegetation_km2": 1.0}],
                  "monthly": [{"month": "2025-01", "status": "valid", "vegetation_km2": 1.0, "observed_pct": 90}],
                  "annual": []}
    crop = {"summary": {"has_cropland": True, "multi_season_pct": 30.0, "multi_season_km2": 1.0,
                        "map_year": 2025, "map_mask_year": 2025, "map_mask_fallback": False}}
    report = build_report(batch=batch, analyses={"vegetation": {"id": "v", "status": "completed"}},
                          results={"vegetation": vegetation}, geometry={"type": "Point", "coordinates": [0, 0]},
                          climate=None, groundwater=None, crop_intensity=crop)
    ids = [finding["rule_id"] for finding in report["findings"]]
    assert ids[ids.index("VEG-01") + 1] == "CRP-01"
    assert report["crop_intensity"] is crop
    assert any(rule["rules"] == "CRP-01" for rule in report["confidence_rules"])


def test_monthly_crop_green_uses_the_years_crop_mask_and_skips_unusable_months():
    mask, row_area = _grid()
    land_cover = {2024: np.array([[CROPS, CROPS, TREES], [TREES, TREES, TREES]], np.uint8),
                  2025: np.array([[CROPS, TREES, TREES], [TREES, TREES, TREES]], np.uint8)}
    green = np.array([[1, 1, 1], [1, 0, 0]], np.uint8)
    cloudy_crops = np.array([[ND, ND, 1], [1, 0, 0]], np.uint8)
    classes = {"2024-01": green, "2024-02": cloudy_crops, "2025-01": green, "2026-01": green}
    monthly = [{"month": label, "status": "valid", "observed_pct": 80.0, "vegetation_km2": 0.04}
               for label in ("2023-01", "2024-01", "2024-02", "2025-01", "2026-01")]
    monthly.append({"month": "2025-02", "status": "no_imagery", "observed_pct": 0.0, "vegetation_km2": None})
    rows = {row["month"]: row for row in monthly_crop_green(monthly, classes.__getitem__, land_cover, CROPS, mask, row_area)}
    # 2023 precedes the first map, 2024-02 has no clear cropland, 2025-02 has no imagery
    assert sorted(rows) == ["2024-01", "2025-01", "2026-01"]
    assert [rows[m]["crop_green_km2"] for m in sorted(rows)] == [0.02, 0.01, 0.01]
    assert rows["2026-01"]["mask_year"] == 2025


def test_water_cycle_adds_crop_green_with_the_same_cloud_screening():
    vegetation, crop = [], []
    for year in (2023, 2024, 2025):
        for month in range(1, 13):
            row = {"month": f"{year}-{month:02d}", "status": "valid", "observed_pct": 20.0 if month == 7 else 90.0}
            vegetation.append({**row, "vegetation_km2": 2.0 + month})
            crop.append({**row, "crop_green_km2": 1.0 + (month if month < 4 else 0)})
    common = {"climate": None, "water": {}, "vegetation": {"monthly": vegetation}, "groundwater_data": {}}
    cycle = water_cycle_timing(**common, crop_green_monthly=crop)
    by_key = {row["key"]: row for row in cycle["variables"]}
    assert by_key["green_km2"]["peak_month"] == "December"
    assert by_key["crop_green_km2"]["peak_month"] == "March"
    assert cycle["months"][6]["crop_green_km2"] is None and cycle["months"][6]["green_km2"] is None
    assert "Crops-only" in cycle["note"]
    plain = water_cycle_timing(**common)
    assert "crop_green_km2" not in {row["key"] for row in plain["variables"]} and "Crops-only" not in plain["note"]


def test_annual_anomalies_separate_crop_green_from_all_vegetation():
    vegetation, crop = [], []
    for year, total, crops in ((2022, 4.0, 1.0), (2023, 4.0, 2.0), (2024, 4.0, 3.0)):
        for month in range(1, 13):
            row = {"month": f"{year}-{month:02d}", "status": "valid", "observed_pct": 90.0}
            vegetation.append({**row, "vegetation_km2": total})
            crop.append({**row, "crop_green_km2": crops})
    common = {"climate": None, "water": {}, "vegetation": {"monthly": vegetation}, "groundwater_data": {},
              "complete_years": [2022, 2023, 2024]}
    data = annual_anomalies(**common, crop_green_monthly=crop)
    assert [(row["key"], row["label"]) for row in data["rows"]] == [
        ("green_km2", "Green cover, all vegetation"), ("crop_green_km2", "Green cover, crops only")]
    assert data["rows"][0]["anomalies"] == {"2022": 0.0, "2023": 0.0, "2024": 0.0}
    assert data["rows"][1]["anomalies"] == {"2022": -50.0, "2023": 0.0, "2024": 50.0}
    assert "Crops-only" in data["note"]
    plain = annual_anomalies(**common)
    assert [row["key"] for row in plain["rows"]] == ["green_km2"] and "Crops-only" not in plain["note"]
