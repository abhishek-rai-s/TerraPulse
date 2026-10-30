import datetime as dt
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box, mapping

from terrapulse.core import from_i16
from terrapulse.db import DB
from terrapulse.grid import build_grid
from terrapulse.api import create_app
from terrapulse.settings import load
from terrapulse.spatial_cache import CellRasterStore
from helpers import make_settings


def test_on_demand_cell_month_cache_fills_touched_cells_for_later_aoi_reuse(tmp_path, monkeypatch):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    discover_calls = []

    def discover(bbox, start, end):
        discover_calls.append((bbox, start, end))
        return [SimpleNamespace(id=f"scene-{len(discover_calls)}", datetime=dt.datetime(2020, 1, 10))], []

    cache = CellRasterStore(S, db, grid, discover_fn=discover)

    def fake_read_day(scenes, subgrid, *_args):
        value = 0.5 if scenes[0].id == "scene-1" else 0.8
        return np.full((subgrid.height, subgrid.width), value, np.float32), [{"id": scenes[0].id, "status": "ok"}]

    monkeypatch.setattr("terrapulse.spatial_cache.read_day", fake_read_day)
    lon, lat = S.region.center_lonlat
    initial = mapping(box(lon - .0007, lat - .0007, lon + .0002, lat + .0007))
    expanded = mapping(box(lon - .0007, lat - .0007, lon + .0014, lat + .0007))

    assert cache.ensure_request(initial, ["2020-01"])["2020-01"] == "valid"
    initial_signature = cache.coverage_signature(initial, ["2020-01"])
    assert cache.ensure_request(initial, ["2020-01"])["2020-01"] == "valid"
    assert len(discover_calls) == 1  # an identical request reads the cache without a catalogue query

    assert cache.ensure_request(expanded, ["2020-01"])["2020-01"] == "valid"
    assert len(discover_calls) == 1
    assert cache.coverage_signature(expanded, ["2020-01"]) != initial_signature

    win = grid.window_for_bounds(grid.to_grid(box(lon - .0007, lat - .0007, lon + .0014, lat + .0007)).bounds)
    merged = cache.read_all("2020-01", win)
    ndvi = from_i16(merged["max_ndvi"])
    left = ndvi[:, :ndvi.shape[1] // 2]
    right = ndvi[:, ndvi.shape[1] // 2:]
    assert np.nanmedian(left) == pytest.approx(.5, abs=1e-3)
    assert np.nanmedian(right) == pytest.approx(.5, abs=1e-3)
    cell = cache.request_cells(expanded)[0]
    _, coverage = cache.read_cell(grid.cell_id(cell[0], cell[1]), "2020-01")
    assert coverage.all()


def test_sparse_api_accepts_a_request_outside_the_legacy_region_without_prefetch(tmp_path):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data")}, "data_source": {"provider": "stac"}}).ensure_dirs()
    app = create_app(S)
    client = TestClient(app)
    geometry = mapping(box(79.995, 19.995, 80.005, 20.005))
    validated = client.post("/api/aoi/validate", json={"geometry": geometry})
    assert validated.status_code == 200, validated.text
    config = client.get("/api/config").json()
    assert config["crs"] == "EPSG:7755" and config["grid_version"] == "india_epsg7755_10m_v1"
    assert config["store"]["mode"] == "sparse" and config["store"]["cached_cells"] == 0
    response = client.post("/api/analyses", json={"geometry": geometry, "start_year": 2020, "end_year": 2020})
    assert response.status_code == 202, response.text
    job = app.state.db.job(response.json()["id"])
    assert job["status"] == "queued" and job["kind"] == "analysis"


def test_coverage_api_reports_distinct_available_years_per_cell(tmp_path):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data")}, "data_source": {"provider": "stac"}}).ensure_dirs()
    app = create_app(S)
    grid = app.state.svc.grid
    lonlat = box(79.999, 19.999, 80.001, 20.001)
    projected = grid.to_grid(lonlat)
    ix, iy = grid.cell_indices((projected.bounds[0] + projected.bounds[2]) / 2,
                               (projected.bounds[1] + projected.bounds[3]) / 2)
    cell_id = grid.cell_id(ix, iy)
    db = app.state.db
    for month, status, valid in (("2020-01", "valid", 500), ("2020-02", "valid", 500),
                                 ("2021-06", "partial", 100), ("2022-01", "no_imagery", 0)):
        db.put_cell_product(S.grid.version, cell_id, month, S.store_hash, status,
                            "unused.zarr", 1000, valid, [], [], 0.1)
    response = TestClient(app).get("/api/coverage", params={"west": 79.99, "south": 19.99,
                               "east": 80.01, "north": 20.01})
    assert response.status_code == 200, response.text
    feature = next(item for item in response.json()["features"] if item["properties"]["cell_id"] == cell_id)
    assert feature["properties"]["year_count"] == 2
    assert feature["properties"]["years"] == [2020, 2021]
    assert feature["properties"]["months"] == 3


def test_coverage_api_aggregates_at_wide_zoom_instead_of_hiding_data(tmp_path):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data")}, "data_source": {"provider": "stac"}}).ensure_dirs()
    app = create_app(S)
    db = app.state.db
    for ix in range(4001):
        db.put_cell_product(S.grid.version, f"{S.grid.version}_{ix}_0", "2020-01", S.store_hash,
                            "valid", "unused.zarr", 10000, 10000, [], [], 0.1)
    response = TestClient(app).get("/api/coverage", params={"west": -180, "south": -90, "east": 180, "north": 90})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["aggregated"] is True
    assert payload["features"]
    assert payload["resolution_km"] > 1
    props = payload["features"][0]["properties"]
    assert props["covered_cells"] <= props["total_cells"]
    assert 0 < props["coverage_pct"] < 100


def test_sparse_worker_completes_requested_area_and_persists_analysis(tmp_path, monkeypatch):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data")}, "data_source": {"provider": "stac"}}).ensure_dirs()
    scene = SimpleNamespace(id="synthetic-scene", datetime=dt.datetime(2020, 1, 10))
    monkeypatch.setattr("terrapulse.spatial_cache.make_discover", lambda _settings: lambda *_args: ([scene], []))
    monkeypatch.setattr("terrapulse.spatial_cache.read_day", lambda _scenes, grid, *_args:
                        (np.full((grid.height, grid.width), .6, np.float32), [{"id": scene.id, "status": "ok"}]))
    app = create_app(S, today=dt.date(2020, 2, 15))
    client = TestClient(app)
    geometry = mapping(box(79.9995, 19.9995, 80.0005, 20.0005))
    response = client.post("/api/analyses", json={"geometry": geometry, "start_year": 2020, "end_year": 2020})
    assert response.status_code == 202, response.text
    aid = response.json()["id"]
    assert app.state.svc.run_one(job_id=aid)
    row = app.state.db.get_analysis(aid)
    assert row["status"] == "completed", row["error"]
    assert (S.analyses_dir / aid / "result.json").exists()
    assert app.state.db.list_cell_products(S.store_hash)
