import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from affine import Affine
from pyproj import CRS
from shapely.geometry import box

from terrapulse.groundwater import GroundwaterService, _depth_surface, _idw_value, load_wris_mappings


ROOT = Path(__file__).resolve().parents[2]


def test_repository_wris_mapping_contains_manual_narmadapuram_alias():
    states, districts = load_wris_mappings(ROOT / "config" / "wris_administrative_mapping.json")
    assert states == {}
    assert districts[("madhya pradesh", "narmadapuram")] == ["Hoshangabad"]


def test_wris_mapping_accepts_state_aliases_and_multiple_district_names(tmp_path):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps({
        "state_aliases": {"Boundary State": "API State"},
        "district_aliases": [{"boundary_state": "Boundary State", "boundary_district": "New Name",
                              "api_districts": ["Old Name", "Alternate Name"]}],
    }), encoding="utf-8")
    states, districts = load_wris_mappings(path)
    assert states["boundary state"] == "API State"
    assert districts[("boundary state", "new name")] == ["Old Name", "Alternate Name"]


def test_wris_mapping_rejects_duplicate_district_aliases(tmp_path):
    path = tmp_path / "mapping.json"
    entry = {"boundary_state": "State", "boundary_district": "District", "api_districts": ["Old"]}
    path.write_text(json.dumps({"state_aliases": {}, "district_aliases": [entry, entry]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate WRIS district mapping"):
        load_wris_mappings(path)


def test_idw_uses_exact_station_value_at_station_location():
    value = _idw_value(0, 0, [0, 4000, 9000], [0, 0, 0], [12, 20, 30])
    assert value == 12


def test_idw_uses_five_kilometre_radius_with_three_stations():
    value = _idw_value(0, 0, [1000, -1000, 0, 9000], [0, 0, 2000, 0], [10, 10, 10, 100])
    assert value == pytest.approx(10)


def test_idw_falls_back_to_ten_kilometres_when_primary_has_fewer_than_three():
    value = _idw_value(0, 0, [1000, 7000], [0, 0], [10, 30])
    expected = (10 / 1000**2 + 30 / 7000**2) / (1 / 1000**2 + 1 / 7000**2)
    assert value == pytest.approx(expected)


def test_idw_returns_no_data_without_stations_in_ten_kilometres():
    assert _idw_value(0, 0, [10001], [0], [10]) is None


def test_depth_surface_is_dem_minus_interpolated_groundwater_elevation():
    dem = np.asarray([[120.0, np.nan]], dtype=np.float32)
    groundwater_elevation = np.asarray([[95.0, 90.0]], dtype=np.float32)
    np.testing.assert_allclose(_depth_surface(dem, groundwater_elevation), [[25.0, np.nan]], equal_nan=True)


def test_annual_map_renders_and_reuses_cached_egm96_image(tmp_path, monkeypatch):
    from terrapulse import terrain

    geom = box(77.3, 23.2, 77.5, 23.3)
    centroid = geom.centroid
    local = CRS.from_proj4(f"+proj=aeqd +lat_0={centroid.y} +lon_0={centroid.x} +datum=WGS84 +units=m +no_defs")
    grid = SimpleNamespace(aoi_mask=np.ones((1, 1), dtype=bool), crs=local,
                           transform=Affine(500, 0, -250, 0, -500, 250), width=1, height=1)
    monkeypatch.setattr(terrain, "build_processing_grid", lambda *_args, **_kwargs: grid)
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    station = {"year": 2023, "station_id": "a", "station_code": "A", "station_name": "Station A",
               "agency": "CGWB", "latitude": centroid.y, "longitude": centroid.x,
               "groundwater_mbgl": 4.0, "groundwater_elevation_m": 100.0,
               "valid_depth_months": 12, "valid_elevation_months": 12}
    service.result = lambda *_args: {"annual_station_values": [station]}
    png, metadata = service.annual_map(geom, 2023, "amsl")
    assert png.startswith(b"\x89PNG")
    assert metadata["legend"]["unit"] == "m EGM96"
    assert metadata["legend"]["min"] == pytest.approx(100.0)
    service.result = lambda *_args: (_ for _ in ()).throw(AssertionError("cache should be reused"))
    cached_png, cached_metadata = service.annual_map(geom, 2023, "amsl")
    assert cached_png == png
    assert cached_metadata == metadata
