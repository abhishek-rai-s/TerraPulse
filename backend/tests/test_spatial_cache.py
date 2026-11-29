import datetime as dt
import shutil
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import zarr
from fastapi.testclient import TestClient
from shapely.geometry import box, mapping

from terrapulse.core import from_i16
from terrapulse.db import DB
from terrapulse.grid import build_grid
from terrapulse.api import create_app
from terrapulse.spatial_cache import CellRasterStore
from helpers import make_settings, make_scene, read_month


def test_compatible_cached_group_is_indexed_for_analysis_reads(tmp_path):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    cache = CellRasterStore(S, db, grid, discover_fn=lambda *_args: pytest.fail("cache hit must not discover scenes"))
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003))
    ix, iy, _, _ = cache.request_cells(geometry)[0]
    cell_id = grid.cell_id(ix, iy)
    arrays = {
        "max_ndvi": np.full((100, 100), 7500, np.int16),
        "min_ndvi": np.full((100, 100), 1000, np.int16),
        "n_valid": np.full((100, 100), 2, np.uint8),
        "n_above": np.full((100, 100), 1, np.uint8),
    }
    coverage = np.ones((100, 100), dtype=bool)
    cache.write_cell(cell_id, "2020-01", arrays, coverage, {
        "status": "valid", "covered_pixels": 10000, "valid_pixels": 10000,
    })

    old_hash = "compatible-old-hash"
    old_path = cache.root.parent / old_hash / cell_id / "2020" / "01.zarr"
    old_path.parent.mkdir(parents=True)
    zarr.open_group(str(cache.cell_path(cell_id, "2020-01")), mode="a", zarr_format=2).attrs["product_hash"] = old_hash
    shutil.move(str(cache.cell_path(cell_id, "2020-01")), str(old_path))

    assert db.list_cell_products(S.store_hash) == []
    assert cache.index_compatible_cache(geometry, ["2020-01"]) == 1
    products = db.list_cell_products(S.store_hash)
    assert len(products) == 1
    assert Path(products[0]["storage_path"]).is_dir()

    with db.tx() as connection:
        connection.execute("DELETE FROM cell_products")
        connection.execute("DELETE FROM spatial_cells")
    assert cache.ensure_request(geometry, ["2020-01"])["2020-01"] == "valid"
    products = db.list_cell_products(S.store_hash)
    assert len(products) == 1
    assert products[0]["cell_id"] == cell_id and products[0]["covered_pixels"] == 10000
    assert Path(products[0]["storage_path"]).is_dir()

    window = grid.window_for_bounds(grid.to_grid(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003)).bounds)
    merged = cache.read_all("2020-01", window)
    assert np.all(merged["max_ndvi"] == 7500)

def test_complete_cache_hit_uses_bulk_index_without_scanning_other_versions(tmp_path, monkeypatch):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    cache = CellRasterStore(S, db, grid, discover_fn=lambda *_args: pytest.fail("cache hit must not discover scenes"))
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003))
    cells = cache.request_cells(geometry)
    arrays = {
        "max_ndvi": np.full((100, 100), 7500, np.int16),
        "min_ndvi": np.full((100, 100), 1000, np.int16),
        "n_valid": np.full((100, 100), 2, np.uint8),
        "n_above": np.full((100, 100), 1, np.uint8),
    }
    coverage = np.ones((100, 100), dtype=bool)
    for ix, iy, _, _ in cells:
        cell_id = grid.cell_id(ix, iy)
        cache.write_cell(cell_id, "2020-01", arrays, coverage, {
            "status": "valid", "covered_pixels": 10000, "valid_pixels": 10000,
        })
        db.put_cell_product(S.grid.version, cell_id, "2020-01", S.store_hash, "valid",
                            cache.cell_path(cell_id, "2020-01"), 10000, 10000, [], [], 0.1)

    monkeypatch.setattr(db, "get_cell_product", lambda *_args: pytest.fail("cache check must use a bulk index query"))
    monkeypatch.setattr(Path, "iterdir", lambda *_args: pytest.fail("a direct cache hit must not scan other versions"))
    assert cache.ensure_request(geometry, ["2020-01"]) == {"2020-01": "valid"}


def test_on_demand_cell_month_cache_fills_touched_cells_for_later_aoi_reuse(tmp_path):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    discover_calls = []

    def discover(bbox, start, end):
        discover_calls.append((bbox, start, end))
        return [SimpleNamespace(id=f"scene-{len(discover_calls)}", datetime=dt.datetime(2020, 1, 10),
                                red="B4", nir="B8", scl="SCL", baseline="test")], []

    cache = CellRasterStore(S, db, grid, discover_fn=discover)

    def fake_read_month(scenes, subgrid, *_args):
        value = 5000 if scenes[0].id == "scene-1" else 8000
        return {"max_ndvi": np.full((subgrid.height, subgrid.width), value, np.int16),
                "min_ndvi": np.full((subgrid.height, subgrid.width), 1000, np.int16),
                "n_valid": np.full((subgrid.height, subgrid.width), 2, np.uint8),
                "n_above": np.full((subgrid.height, subgrid.width), 1, np.uint8)}, [{"id": scenes[0].id, "status": "ok"}]
    cache.read_month = fake_read_month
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


@pytest.mark.parametrize("product", ["vegetation", "water"])
def test_no_imagery_retries_only_recent_completed_months(tmp_path, product):
    from terrapulse.run_logging import collect_timings
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    calls = []

    def discover(_bbox, start, _end):
        calls.append(start.strftime("%Y-%m"))
        return [], []

    cache = CellRasterStore(S, db, grid, discover_fn=discover, product=product)
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003))
    labels = ["2020-09", "2020-10", "2020-11", "2020-12"]
    today = dt.date(2021, 1, 15)
    timings = []
    with collect_timings(timings.append):
        assert set(cache.ensure_request(geometry, labels, today=today).values()) == {"no_imagery"}
    assert len(timings) == len(cache.request_cells(geometry)) * len(labels)
    assert all(item["process"] == "Cache write" and item["status"] == "Completed" for item in timings)
    calls.clear()
    with db.tx() as connection:
        connection.execute("DELETE FROM cell_products WHERE month = ?", ("2020-12",))

    assert set(cache.ensure_request(geometry, labels, today=today).values()) == {"no_imagery"}
    assert calls == ["2020-10", "2020-11", "2020-12"]

    calls.clear()
    cache.ensure_request(geometry, ["2020-08"], today=today)
    assert calls == ["2020-08"]

    scene = SimpleNamespace(
        id="new-scene", datetime=dt.datetime(2020, 10, 10),
        red="B4", nir="B8", scl="SCL", baseline="test",
    )
    cache.discover = lambda *_args: ([scene], [])
    cache.read_month = lambda _scenes, subgrid, *_args: (
        {name: np.ones((subgrid.height, subgrid.width), dtype=dtype)
         for name, (dtype, _fill) in cache.vars.items()},
        [{"id": scene.id, "status": "ok"}],
    )
    assert cache.ensure_request(geometry, ["2020-10"], today=today) == {"2020-10": "valid"}
    cache.discover = lambda *_args: pytest.fail("valid cached imagery must not be rechecked")
    assert cache.ensure_request(geometry, ["2020-10"], today=today) == {"2020-10": "valid"}


def test_sparse_api_accepts_a_request_outside_the_legacy_region_without_prefetch(tmp_path):
    S = make_settings(tmp_path)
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
    S = make_settings(tmp_path)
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
    db.put_cell_product(S.grid.version, cell_id, "2020-03", "water-hash", "valid",
                        "unused.zarr", 1000, 500, [], [], 0.1, product="water")
    response = TestClient(app).get("/api/coverage", params={"west": 79.99, "south": 19.99,
                               "east": 80.01, "north": 20.01})
    assert response.status_code == 200, response.text
    feature = next(item for item in response.json()["features"] if item["properties"]["cell_id"] == cell_id)
    # Vegetation has 2 years, water has 1, and land cover has none:
    # the average across all three cached data types is 1.0.
    assert feature["properties"]["year_count"] == 1.0
    assert feature["properties"]["vegetation_years"] == [2020, 2021]
    assert feature["properties"]["water_years"] == [2020]
    assert feature["properties"]["lulc_years"] == []
    assert feature["properties"]["years"] == [2020, 2021]
    assert feature["properties"]["months"] == 4


def test_coverage_api_aggregates_at_wide_zoom_instead_of_hiding_data(tmp_path):
    S = make_settings(tmp_path)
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
    S = make_settings(tmp_path)
    scene = make_scene(tmp_path, "synthetic-scene", S, 2000, 8000, 4, dt.date(2020, 1, 10))
    app = create_app(S, today=dt.date(2020, 2, 15))
    app.state.svc.store.discover = lambda *_args: ([scene], [])
    app.state.svc.store.read_month = read_month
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
