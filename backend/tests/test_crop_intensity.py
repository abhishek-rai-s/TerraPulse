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


# ------------------------------------------------------------------ agricultural seasons
from terrapulse.crop_intensity import (  # noqa: E402
    AGRI_COMBINATION_ITEMS, agri_combination, agri_crop_layer, agri_year_label, agri_year_months, agri_years,
    compute_agri_crop_intensity,
)
from terrapulse.settings import DEFAULT_AGRI_SEASONS  # noqa: E402

KHARIF, RABI, ZAID = 1, 2, 4


def test_agricultural_year_runs_june_to_may():
    months = agri_year_months(2023, DEFAULT_AGRI_SEASONS)
    assert months["kharif"] == ["2023-06", "2023-07", "2023-08", "2023-09", "2023-10"]
    assert months["rabi"] == ["2023-11", "2023-12", "2024-01", "2024-02"]
    assert months["zaid"] == ["2024-03", "2024-04", "2024-05"]
    assert agri_year_label(2023) == "2023-24" and agri_year_label(2099) == "2099-00"
    # 2017-2025 analysis: 2017-18 to 2024-25; 2025-26 needs 2026 months
    assert agri_years(2017, 2025, DEFAULT_AGRI_SEASONS, "2026-11") == list(range(2017, 2025))
    # a year whose May has not ended is left out
    assert agri_years(2023, 2025, DEFAULT_AGRI_SEASONS, "2025-04") == [2023]


def test_combination_sets_one_bit_per_vegetated_season_and_no_data_only_when_nothing_observed():
    V, N = 1, 0
    seasons = {"kharif": np.array([[V, V, ND, N, ND]], np.uint8),
               "rabi": np.array([[V, N, V, N, ND]], np.uint8),
               "zaid": np.array([[V, N, ND, ND, ND]], np.uint8)}
    assert agri_combination(seasons).tolist() == [[7, KHARIF, RABI, 0, ND]]


def test_agricultural_statistics_combinations_and_fallback_mask():
    mask, row_area = _grid()
    comb = np.array([[KHARIF, KHARIF | RABI, 7], [0, ND, RABI | ZAID]], np.uint8)
    lulc = np.array([[CROPS, CROPS, CROPS], [CROPS, CROPS, TREES]], np.uint8)
    written = {}
    result = compute_agri_crop_intensity({2023: comb, 2024: comb, 2025: None}, {2023: lulc}, CROPS, mask, row_area,
                                         agri_seasons=DEFAULT_AGRI_SEASONS,
                                         write_raster=lambda year, mask_year, array: written.setdefault(year, array))
    rows = {row["year"]: row for row in result["annual"]}
    r = rows[2023]
    assert r["label"] == "2023-24" and not r["mask_fallback"]
    assert (r["kharif_only_km2"], r["kharif_rabi_km2"], r["all_three_km2"], r["no_crop_km2"]) == (0.01, 0.01, 0.01, 0.01)
    assert r["rabi_zaid_km2"] == 0                      # that cell is trees
    assert r["no_data_km2"] == 0.01
    assert r["cropland_km2"] == pytest.approx(0.05)
    assert r["cropped_km2"] == pytest.approx(0.03)
    assert r["multi_season_km2"] == pytest.approx(0.02)
    assert (r["kharif_km2"], r["rabi_km2"], r["zaid_km2"]) == (0.03, 0.02, 0.01)
    assert r["cropping_intensity_pct"] == pytest.approx(200.0)       # (1 + 2 + 3) seasons / 3 cells
    assert sum(r[item["key"]] for item in AGRI_COMBINATION_ITEMS) + r["no_data_km2"] == pytest.approx(r["cropland_km2"])
    assert written[2023].tolist() == [[KHARIF, 3, 7], [0, ND, NOT_CROPLAND]]
    assert rows[2024]["mask_fallback"] and rows[2024]["mask_year"] == 2023
    assert rows[2025].get("cropland_km2") is None and "status_reason" in rows[2025]
    summary = result["summary"]
    assert summary["map_label"] == "2024-25" and summary["map_mask_fallback"]
    assert summary["dominant"]["label"] in ("Kharif only", "Rabi + Kharif", "Rabi + Zaid + Kharif")
    assert "change" not in summary                     # only one year has its own mask


def test_agricultural_layer_colours_combinations_and_hides_the_rest():
    rgba, legend = agri_crop_layer(np.array([[0, 7, NOT_CROPLAND, ND]], np.uint8))
    assert rgba[0, 0, 3] == 255 and rgba[0, 1, 3] == 255 and rgba[0, 2, 3] == 0 and rgba[0, 3, 3] == 0
    labels = [item["label"] for item in legend["items"]]
    assert labels[:4] == ["No crop", "Rabi only", "Zaid only", "Kharif only"] and labels[-1].startswith("Not cropland")


def test_finding_prefers_agricultural_seasons():
    agri = {"summary": {"has_cropland": True, "multi_season_pct": 55.0, "multi_season_km2": 2.0, "map_label": "2024-25",
                        "map_mask_fallback": False, "dominant": {"label": "Kharif + Rabi", "pct": 48.0}}}
    calendar = {"summary": {"has_cropland": True, "multi_season_pct": 10.0, "multi_season_km2": 1.0, "map_year": 2025}}
    finding = crop_intensity_finding(calendar, [], agri)
    assert finding["observation"].startswith("55% of cropland (2.00 km²) was green in two or more crop seasons")
    assert "2024-25" in finding["observation"] and "Kharif + Rabi" in finding["observation"]
    assert crop_intensity_finding(calendar, [], None)["observation"].startswith("10% of cropland")


def test_crop_results_reads_each_month_once_and_saves_all_three_products(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import terrapulse.analysis as analysis
    import terrapulse.crop_results as crop_results
    from terrapulse.core import Thresholds, classify

    mask, row_area = np.ones((1, 2), bool), np.array([0.01])
    lulc = np.array([[CROPS, TREES]], np.uint8)
    # cell 0 green in Kharif (Jul) and Rabi (Jan); cell 1 green all year
    green = {"2023-07", "2024-01"}
    reads = []

    def month_arrays(_store, th, label, _ctx):
        reads.append(label)
        mx = np.array([0.8 if label in green else 0.2, 0.8], np.float32).reshape(1, 2)
        n = np.full((1, 2), 3, np.uint16)
        high = np.where(mx > 0.4, 3, 0).astype(np.uint16)
        cls, _ = classify(mx, mx, n, high, th)
        return cls, mx, mx, n, high

    monkeypatch.setattr(analysis, "month_arrays", month_arrays)
    monkeypatch.setattr(analysis, "prepare", lambda *_a: SimpleNamespace(mask=mask, row_area=row_area))
    monkeypatch.setattr(analysis, "analysis_thresholds", lambda *_a: Thresholds())
    monkeypatch.setattr(analysis, "load_annual_categories", lambda *_a: np.array([[2, 4]], np.uint8))
    monkeypatch.setattr(analysis, "write_tif", lambda path, *_a: path.write_bytes(b"tif"))
    monkeypatch.setattr(crop_results, "crop_inputs", lambda *_a: (CROPS, {2023: "k"}))
    monkeypatch.setattr(crop_results, "crop_land_cover", lambda *_a: {2023: lulc})

    months = [f"{y}-{m:02d}" for y in (2023, 2024) for m in range(1, 13)]
    veg = {"years": [2023, 2024], "annual": [{"year": 2023}, {"year": 2024}],
           "monthly": [{"month": m, "status": "valid", "vegetation_km2": 0.01, "observed_pct": 100.0} for m in months]}
    rows = {"veg": {"id": "veg", "status": "completed", "geometry": "{}", "finished": "t"},
            "area": {"id": "area", "status": "completed", "geometry": "{}", "finished": "t"}}
    for aid, result in (("veg", veg), ("area", {"years": [2023], "annual": []})):
        (tmp_path / aid).mkdir()
        (tmp_path / aid / "result.json").write_text(json.dumps(result))
    S = SimpleNamespace(analyses_dir=tmp_path, agri_seasons=DEFAULT_AGRI_SEASONS)
    db = SimpleNamespace(get_analysis=rows.get)
    import datetime as dt
    out = crop_results.crop_results(S, None, db, None, "veg", "area", today=dt.date(2026, 1, 15))

    assert sorted(reads) == months                         # one read per month
    agri = {row["label"]: row for row in out["agricultural"]["annual"]}
    assert list(agri) == ["2023-24"]                       # 2024-25 needs 2025 months
    assert agri["2023-24"]["kharif_rabi_km2"] == 0.01 and agri["2023-24"]["cropland_km2"] == 0.01
    assert [row["year"] for row in out["calendar"]["annual"]] == [2023, 2024]
    assert {row["month"] for row in out["monthly_green"]} == set(months)
    assert crop_results.agri_raster_path(S, "veg", "area", 2023).is_file()
    # saved: a second call reads the file without touching the store
    reads.clear()
    again = crop_results.crop_results(S, None, db, None, "veg", "area", today=dt.date(2026, 1, 15))
    assert again["key"] == out["key"] and reads == []
