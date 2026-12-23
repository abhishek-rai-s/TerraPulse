import numpy as np

from terrapulse.core import CLASS_NODATA
from terrapulse.crop_change import (
    BOTH, FEWER, GAINED, LOST, MORE, NEITHER, NO_CHANGE, NO_DATA, SHIFT, _zones, change_layer, compare_years,
    crop_count, rainfall_evidence, round_to_total, summarise,
)
from terrapulse.crop_intensity import NOT_CROPLAND

NC, ND = NOT_CROPLAND, CLASS_NODATA
K, R, Z = 1, 2, 4
SEASONS = {"kharif": [6, 7, 8, 9, 10], "rabi": [11, 12, 1, 2], "zaid": [3, 4, 5]}


def _case():
    # row 0: no crop->K (more), K->K+R (more), K+R+Z->R+Z (fewer), R->Z (shift)
    # row 1: R+Z->R+Z (same), cropland->not cropland, no data->K, outside the area
    first = np.array([[0, K, K | R | Z, R], [R | Z, K, ND, ND]], np.uint8)
    last = np.array([[K, K | R, R | Z, Z], [R | Z, NC, K, ND]], np.uint8)
    mask = np.array([[True, True, True, True], [True, True, True, False]])
    row_area = np.array([0.01, 0.01])            # 1 ha per pixel
    return first, last, mask, row_area


def test_crop_count_counts_green_seasons():
    assert crop_count(np.array([0, 1, 3, 6, 7], np.uint8)).tolist() == [0, 1, 2, 2, 3]


def test_compare_years_classifies_and_masks_pixels():
    first, last, mask, row_area = _case()
    out = compare_years(first, last, mask, row_area)
    assert out["change"].tolist() == [[MORE, MORE, FEWER, SHIFT], [NO_CHANGE, NC, NO_DATA, ND]]
    assert out["seasons"]["zaid"].tolist() == [[NEITHER, NEITHER, BOTH, GAINED], [BOTH, NC, NO_DATA, ND]]
    assert out["seasons"]["rabi"].tolist()[0] == [NEITHER, GAINED, BOTH, LOST]
    assert out["seasons"]["kharif"].tolist()[0] == [GAINED, BOTH, LOST, NEITHER]
    areas = out["areas"]
    assert round(areas["compared_km2"], 6) == 0.05
    assert round(areas["one_year_only_km2"], 6) == 0.01 and round(areas["no_data_km2"], 6) == 0.01
    assert round(areas["transitions"][(0, 1)], 6) == 0.01 and round(areas["transitions"][(1, 2)], 6) == 0.01
    assert round(areas["transitions"][(3, 2)], 6) == 0.01


def test_summary_transitions_add_up_to_compared_cropland():
    first, last, mask, row_area = _case()
    out = compare_years(first, last, mask, row_area)
    summary = summarise(out["areas"], 2017, 2025, _zones(out["change"], mask, row_area))
    assert summary["first_label"] == "2017-18" and summary["last_label"] == "2025-26"
    assert summary["compared_ha"] == 5.0 and summary["excluded_ha"] == 2.0
    assert (summary["more_ha"], summary["fewer_ha"], summary["shift_ha"], summary["no_change_ha"]) == (2.0, 1.0, 1.0, 1.0)
    assert round(sum(row["ha"] for row in summary["transitions"]), 6) == summary["compared_ha"]
    assert round(sum(row["pct"] for row in summary["transitions"]), 6) == 100.0
    labels = [row["label"] for row in summary["transitions"]]
    assert labels[:6] == ["No crop to single crop", "Single crop to double crop", "Double crop to triple crop",
                          "Single crop to no crop", "Double crop to single crop", "Triple crop to double crop"]
    assert labels[-2:] == ["Same number of crops, different seasons", "No change (same seasons)"]
    seasons = {row["season"]: row for row in summary["seasons"]}
    assert (seasons["kharif"]["gained_ha"], seasons["kharif"]["lost_ha"], seasons["kharif"]["net_ha"]) == (1.0, 1.0, 0.0)
    assert (seasons["zaid"]["gained_ha"], seasons["zaid"]["lost_ha"], seasons["zaid"]["net_ha"]) == (1.0, 0.0, 1.0)
    assert [row["season"] for row in summary["seasons"]] == ["rabi", "zaid", "kharif"]


def test_other_transitions_are_listed_only_when_present():
    first = np.array([[0, 3]], np.uint8)
    last = np.array([[7, 7]], np.uint8)
    out = compare_years(first, last, np.ones((1, 2), bool), np.array([0.01]))
    summary = summarise(out["areas"], 2020, 2021, [])
    other = [row["label"] for row in summary["transitions"] if not row.get("main") and row["kind"] in ("more", "fewer")]
    assert other == ["No crop to triple crop"]


def test_round_to_total_keeps_the_sum():
    values = [33.333, 33.333, 33.334]
    assert sum(round_to_total(values, 0)) == 100
    assert round(sum(round_to_total([0.15, 0.15, 0.15, 0.55], 1)), 6) == 1.0


def test_rainfall_is_a_possible_cause_only_with_a_large_difference_in_the_same_direction():
    def monthly(year, mm):
        return [{"month": f"{year + (m < 6)}-{m:02d}", "precipitation_mm": mm, "is_partial": False}
                for m in range(1, 13)]
    climate = monthly(2017, 50) + monthly(2025, 80)
    assert rainfall_evidence(climate, 2017, 2025, SEASONS, 10)["possible_cause"] is True
    assert rainfall_evidence(climate, 2017, 2025, SEASONS, -10)["possible_cause"] is False
    small = monthly(2017, 50) + monthly(2025, 52)
    assert rainfall_evidence(small, 2017, 2025, SEASONS, 10)["possible_cause"] is False
    assert rainfall_evidence(monthly(2017, 50), 2017, 2025, SEASONS, 10) is None


def test_change_layer_marks_no_data_and_keeps_basemap_clear():
    categories = np.array([[MORE, NO_DATA, NC, ND]], np.uint8)
    rgba, legend = change_layer(categories, "change")
    assert rgba[0, 0, 3] == 255 and rgba[0, 1, 3] == 255
    assert rgba[0, 2, 3] == 0 and rgba[0, 3, 3] == 0
    assert legend["items"][0]["color"] == "#1b9e9a"


def test_rules_are_assigned_once_in_the_order_3_4_2_1_5():
    from terrapulse.crop_change import (
        RULE_KHARIF_TO_ZAID, RULE_LOST, RULE_NO_CHANGE, RULE_OTHER, RULE_TO_THREE, RULE_ZAID_GAINED, rule_array)
    first = np.array([[K | R, K, R, R | K, R, 0, K | Z]], np.uint8)
    last = np.array([[R | Z, 0, R | Z, K | R | Z, R, K, Z]], np.uint8)
    out = compare_years(first, last, np.ones(first.shape, bool), np.array([0.01]))
    rules = rule_array(first, last, out["change"])
    # K+R -> R+Z: Kharif lost and Zaid gained (rule 3 wins over rule 1); K -> none: rule 4; R -> R+Z: rule 1;
    # R+K -> all three: rule 2 (also Zaid gained); unchanged: rule 5; none -> K: other; K+Z -> Z: rule 4
    assert rules.tolist() == [[RULE_KHARIF_TO_ZAID, RULE_LOST, RULE_ZAID_GAINED, RULE_TO_THREE, RULE_NO_CHANGE,
                               RULE_OTHER, RULE_LOST]]


def test_decision_areas_add_up_and_small_patches_leave_the_map_only():
    from pyproj import CRS
    from rasterio.transform import from_origin
    from terrapulse.crop_change import SMALL_PATCH, decision_summary, rule_array
    first = np.full((4, 4), R, np.uint8); last = first.copy()
    last[:2, :2] = R | Z            # 4 ha of Zaid gained
    last[3, 3] = 0                  # 1 ha of Rabi lost, alone
    out = compare_years(first, last, np.ones(first.shape, bool), np.full(4, 0.04))   # 4 ha per pixel
    rules = rule_array(first, last, out["change"])
    summary, map_array = decision_summary(rules, np.ones(first.shape, bool), np.full(4, 0.04), 1,
                                          from_origin(500000, 2600000, 200, 200), CRS.from_epsg(32643))
    assert round(sum(row["ha"] for row in summary["rules"]), 6) == 64.0
    assert round(sum(row["pct"] for row in summary["rules"]), 6) == 100.0
    assert summary["small_patch_ha"] == 0.0 and SMALL_PATCH not in map_array      # 4 ha patches are kept
    assert [patch["label"] for patch in summary["patches"]] == ["Zaid gained", "Rabi or Kharif lost, no season gained"]
    assert summary["patches"][0]["ha"] == 16.0 and -180 <= summary["patches"][0]["lon"] <= 180


def test_observation_counts_treat_months_without_imagery_as_zero():
    from terrapulse.crop_change import observation_counts
    monthly = [{"month": f"2017-{m:02d}", "mean_valid_obs": 2.0, "observed_pct": 90} for m in range(6, 13)]
    monthly += [{"month": f"2018-{m:02d}", "mean_valid_obs": 1.0, "observed_pct": 90} for m in range(1, 6)]
    monthly[1] = {"month": "2017-07", "mean_valid_obs": None, "observed_pct": 0.0}
    counts = observation_counts(monthly, [2017], SEASONS)["2017"]
    assert counts["kharif"] == {"observations": 8.0, "months": 5, "months_without": 1}
    assert counts["zaid"]["observations"] == 3.0
