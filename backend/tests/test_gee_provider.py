import datetime as dt
from types import SimpleNamespace

import numpy as np
import rasterio
from rasterio.transform import Affine
from shapely.geometry import box, mapping

from terrapulse.db import DB
from terrapulse.fetch import make_discover
from terrapulse.grid import build_grid
from terrapulse.settings import load
from terrapulse.spatial_cache import CellRasterStore
from helpers import make_settings


def test_gee_provider_is_selected_without_touching_live_credentials(monkeypatch):
    monkeypatch.setenv("GEE_PROJECT_ID", "test-project")
    calls = []
    def fake_discover(settings, bbox, start, end):
        calls.append((bbox, start, end))
        return ["scene"], []

    from terrapulse import gee
    monkeypatch.setattr(gee, "discover_gee", fake_discover)
    settings = load(overrides={"data_source": {"provider": "gee"}})
    fn = make_discover(settings)
    result = fn((70, 20, 71, 21), __import__("datetime").date(2024, 1, 1), __import__("datetime").date(2024, 1, 31))
    assert result == (["scene"], [])
    assert calls and calls[0][0] == (70, 20, 71, 21)


def test_provider_and_collection_are_part_of_sparse_product_hash(monkeypatch):
    monkeypatch.setenv("GEE_PROJECT_ID", "test-project")
    stac = load(overrides={"data_source": {"provider": "stac"}})
    gee_settings = load(overrides={"data_source": {"provider": "gee"}})
    assert stac.store_hash != gee_settings.store_hash


def test_missing_gee_project_has_actionable_error(monkeypatch):
    from terrapulse.gee import GEEError, _ee
    monkeypatch.delenv("GEE_PROJECT_ID", raising=False)
    settings = SimpleNamespace(data_source=SimpleNamespace(gee_project_id=""))
    try:
        _ee(settings)
    except GEEError as exc:
        assert "project_id" in str(exc)
    else:
        raise AssertionError("Expected missing-project configuration to fail")


def test_monthly_geotiff_band_order_types_alignment_and_nodata(tmp_path):
    from terrapulse.core import NODATA_I16
    from terrapulse.gee import validate_monthly_geotiff
    S = make_settings(tmp_path)
    grid = build_grid(S)
    h, w = grid.height, grid.width
    raw = np.zeros((4, h, w), dtype=np.int32)
    raw[0] = 6500
    raw[1] = 2200
    raw[2] = 3
    raw[3] = 2
    raw[0, 0, 0] = raw[1, 0, 0] = NODATA_I16
    raw[2, 0, 0] = raw[3, 0, 0] = 0
    path = tmp_path / "monthly.tif"
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=4, dtype="int32",
                       crs=grid.crs, transform=grid.transform) as dst:
        dst.write(raw)
    arrays = validate_monthly_geotiff(path, grid, 31)
    assert list(arrays) == ["max_ndvi", "min_ndvi", "n_valid", "n_above"]
    assert arrays["max_ndvi"].dtype == np.int16 and arrays["n_valid"].dtype == np.uint8
    assert arrays["max_ndvi"][1, 1] == 6500 and arrays["n_valid"][1, 1] == 3
    assert arrays["max_ndvi"][0, 0] == NODATA_I16 and arrays["n_valid"][0, 0] == 0


def test_monthly_geotiff_rejects_shifted_transform(tmp_path):
    from terrapulse.gee import GEEError, validate_monthly_geotiff
    S = make_settings(tmp_path)
    grid = build_grid(S)
    path = tmp_path / "shifted.tif"
    with rasterio.open(path, "w", driver="GTiff", width=grid.width, height=grid.height, count=4,
                       dtype="int32", crs=grid.crs, transform=grid.transform * Affine.translation(1, 0)) as dst:
        dst.write(np.zeros((4, grid.height, grid.width), dtype=np.int32))
    try:
        validate_monthly_geotiff(path, grid, 31)
    except GEEError as exc:
        assert "transform" in str(exc)
    else:
        raise AssertionError("Shifted monthly raster must be rejected")


def test_gee_monthly_cache_fills_and_reuses_full_cells(tmp_path, monkeypatch):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data")},
                        "cache": {"mode": "sparse"},
                        "data_source": {"provider": "gee", "gee_project_id": "test-project"}}).ensure_dirs()
    grid = build_grid(S)
    db = DB(S.db_path)
    scene = SimpleNamespace(id="mock-s2-scene", datetime=dt.datetime(2020, 1, 10, tzinfo=dt.timezone.utc),
                            red="B4", nir="B8", scl="SCL", baseline="COPERNICUS/S2_SR_HARMONIZED")
    monkeypatch.setattr("terrapulse.spatial_cache.make_discover", lambda _settings: lambda *_args: ([scene], []))
    calls = []

    def fake_month(_settings, scenes, subgrid, valid_classes, retries):
        value = 5000 if not calls else 8000
        calls.append((subgrid.width, subgrid.height, tuple(valid_classes), retries))
        return {"max_ndvi": np.full((subgrid.height, subgrid.width), value, np.int16),
                "min_ndvi": np.full((subgrid.height, subgrid.width), 1000, np.int16),
                "n_valid": np.full((subgrid.height, subgrid.width), 2, np.uint8),
                "n_above": np.full((subgrid.height, subgrid.width), 1, np.uint8)}, [{"id": scene.id, "status": "ok"}]

    monkeypatch.setattr("terrapulse.gee.read_month_gee", fake_month)
    cache = CellRasterStore(S, db, grid)
    lon, lat = S.region.center_lonlat
    initial = mapping(box(lon - .0007, lat - .0007, lon + .0002, lat + .0007))
    expanded = mapping(box(lon - .0007, lat - .0007, lon + .0014, lat + .0007))
    assert cache.ensure_request(initial, ["2020-01"])["2020-01"] == "valid"
    first_call_count = len(calls)
    assert first_call_count >= 1
    common = {S.grid.version + f"_{ix}_{iy}" for ix, iy, _, _ in cache.request_cells(initial)}
    cell_id = next(iter(common))
    arrays, coverage = cache.read_cell(cell_id, "2020-01")
    assert coverage.all()  # the first AOI populates the whole 1 km cell
    assert cache.ensure_request(expanded, ["2020-01"])["2020-01"] == "valid"
    assert len(calls) == first_call_count  # this expanded AOI still touches only that cell
    arrays, coverage = cache.read_cell(cell_id, "2020-01")
    values = set(np.unique(arrays["max_ndvi"][coverage]).tolist())
    assert values == {5000}
    group = cache._open_group(cell_id, "2020-01")
    assert group.attrs["processing_version"] == "gee_monthly_metrics_v1"
    assert group.attrs["band_names"] == ["max_ndvi", "min_ndvi", "n_valid", "n_above"]
    calls_after_expansion = len(calls)
    cache.ensure_request(expanded, ["2020-01"])
    assert len(calls) == calls_after_expansion
