import datetime as dt, io, json, zipfile, numpy as np, pytest, rasterio, shapefile
from fastapi.testclient import TestClient
from pyproj import Transformer
from shapely.geometry import box, mapping, Polygon, Point
from shapely.ops import transform as transform_geometry
from terrapulse.api import create_app
from terrapulse.grid import build_grid
from terrapulse.analysis import prepare
from terrapulse.db import DB
from terrapulse.spatial_cache import CellRasterStore, SpatialCacheError
from helpers import *

D = dt.date; TODAY = D(2020, 12, 15)

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("w"); S = make_settings(tmp); scenes = []
    for m in (1, 2, 4, 6, 7): scenes += veg_month(tmp, S, f"v{m}_", 2020, m)
    scenes.append(make_scene(tmp, "cloud", S, 2000, 4000, 9, D(2020, 5, 4)))           # May: only cloudy imagery
    app = create_app(S, today=TODAY)
    app.state.svc.store.discover = discover_from(scenes)
    app.state.svc.store.read_month = read_month
    app.state.db.log_scenes(scenes)
    return {"S": S, "db": app.state.db, "grid": app.state.svc.grid, "client": TestClient(app),
            "app": app, "tmp": tmp, "scenes": scenes, "store": app.state.svc.store}

REGION = mapping(box(*make_settings.__globals__["load"]().bounds_lonlat)) if False else None
def region_geom(S): return mapping(box(*S.bounds_lonlat))
def run(w, geom, y0=2020, y1=2020):
    c = w["client"]; r = c.post("/api/analyses", json={"geometry": geom, "start_year": y0, "end_year": y1}); assert r.status_code == 202, r.text
    aid = r.json()["id"]; w["app"].state.svc.wait(aid) if aid in w["app"].state.svc.futures else None; return aid, c.get(f"/api/analyses/{aid}").json()


@pytest.mark.parametrize(("failed_step", "restart_worker", "version"), [
    ("", False, 2), ("runoff", False, 2), ("terrain", False, 2), ("vegetation", False, 2), ("area_profile", False, 2),
    ("", True, 2), ("runoff", True, 2), ("", True, 1),
])
def test_batch_runs_in_order_and_continues_after_failure(tmp_path, monkeypatch, failed_step, restart_worker, version):
    from terrapulse.analysis import AnalysisError
    settings = make_settings(tmp_path)
    app = create_app(settings, today=dt.date(2021, 1, 15))
    service, db, client = app.state.svc, app.state.db, TestClient(app)
    app.state.run_logger.root = tmp_path / "run_logs"
    service.run_logger = app.state.run_logger
    geometry = region_geom(settings)
    events = []

    def submit_product(_geometry, product):
        aid = f"batch-test-{product}"
        db.create_analysis(aid, aid, geometry, list(box(*settings.bounds_lonlat).bounds), 2020, 2020, "test", product)
        return aid, False

    monkeypatch.setattr(service, "submit_terrain", lambda geom: submit_product(geom, "terrain"))
    monkeypatch.setattr(service, "submit", lambda geom, _y0, _y1, product: submit_product(geom, product))
    monkeypatch.setattr(service, "submit_area_profile", lambda geom, _y0, _y1: submit_product(geom, "area_profile"))

    def run_product(aid):
        product = db.get_analysis(aid)["product"]
        events.append(product)
        if restart_worker and product == "vegetation" and events.count("vegetation") == 1:
            raise SystemExit("simulate worker interruption")
        if product == failed_step:
            raise AnalysisError(f"{product} failed")
        directory = settings.analyses_dir / aid
        directory.mkdir(parents=True, exist_ok=True)
        result = {"product": product}
        if product == "terrain":
            result["rasters"] = {"downstream_index": "downstream.tif", "contributing_area_km2": "area.tif"}
            (directory / "downstream.tif").write_bytes(b"grid")
            (directory / "area.tif").write_bytes(b"grid")
        (directory / "result.json").write_text(json.dumps(result))

    def build_runoff(directory, _geometry, _threshold, job_id, _check_cancel):
        events.append("runoff")
        if failed_step == "runoff":
            raise ValueError("runoff failed")
        output = directory / "runoff"
        output.mkdir(exist_ok=True)
        (output / f"{job_id}.geojson").write_text('{"type":"FeatureCollection","features":[]}')

    monkeypatch.setattr(service, "_run", run_product)
    monkeypatch.setattr("terrapulse.runoff.build_runoff", build_runoff)
    response = client.post("/api/analysis-batches", json={
        "geometry": geometry, "start_year": 2020, "end_year": 2020,
    })
    assert response.status_code == 202, response.text
    batch_id = response.json()["id"]
    if version == 1:
        db.update_analysis_batch(batch_id, sequence_version=1)
    run_id = response.json()["run_id"]
    assert client.get(f"/api/analysis-batches/{batch_id}").json()["step"] == 0
    assert client.get(f"/api/analysis-batches/{batch_id}").json()["run_id"] == run_id
    if restart_worker:
        with pytest.raises(SystemExit):
            service.run_one(job_id=batch_id)
        db.recover_abandoned_jobs()
    assert service.run_one(job_id=batch_id)
    result = client.get(f"/api/analysis-batches/{batch_id}").json()
    assert result["status"] == "completed" and result["step"] == 5 and result["sequence_version"] == version
    assert events == ((["area_profile"] if version == 2 else []) +
                      ["terrain"] + ([] if failed_step == "terrain" else ["runoff"]) +
                      ["vegetation"] + (["vegetation"] if restart_worker else []) + ["water"] +
                      (["area_profile"] if version == 1 else []))
    expected_errors = {
        "": [], "runoff": ["Runoff: runoff failed"], "vegetation": ["Vegetation: vegetation failed"],
        "terrain": ["Terrain: terrain failed", "Runoff: Runoff skipped because terrain did not complete"],
        "area_profile": ["Site Profile: area_profile failed"],
    }
    assert result["errors"] == expected_errors[failed_step]
    assert all(result[f"{name}_id"] for name in ("terrain", "vegetation", "water", "area_profile"))
    assert bool(result["runoff_id"]) == (failed_step != "terrain")
    report = (tmp_path / "run_logs" / run_id[4:8] / run_id[8:10] / f"{run_id}.md").read_text(encoding="utf-8")
    assert "Detailed Process Timing" in report
    assert "Terrain processing" in report
    assert f"| Site Profile (LULC) | {'Failed' if failed_step == 'area_profile' else 'Completed'} | 1 |" in report
    assert "Results displayed | Unavailable" in report
    if failed_step:
        assert "Run Status | Completed with errors" in report
    else:
        assert "Run Status | Completed" in report


def test_batch_sequence_migration_preserves_existing_jobs(tmp_path):
    import sqlite3
    from terrapulse.db import MIGRATIONS
    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as connection:
        for migration in MIGRATIONS[:-1]:
            connection.executescript(migration)
        connection.execute(f"PRAGMA user_version={len(MIGRATIONS) - 1}")
        connection.execute("INSERT INTO processing_jobs(id,kind,status,available_at,created,updated) VALUES('legacy','batch','queued','','','')")
        connection.execute("INSERT INTO analysis_batches(id,geometry,start_year,end_year,step) VALUES('legacy','{}',2020,2020,2)")
    batch = DB(path).analysis_batch("legacy")
    assert batch["sequence_version"] == 1 and batch["step"] == 2


def test_queued_batch_cancellation_finalizes_its_report(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings, today=dt.date(2021, 1, 15))
    app.state.run_logger.root = tmp_path / "run_logs"
    app.state.svc.run_logger = app.state.run_logger
    client = TestClient(app)
    response = client.post("/api/analysis-batches", json={
        "geometry": region_geom(settings), "start_year": 2020, "end_year": 2020,
    })
    assert response.status_code == 202
    run_id = response.json()["run_id"]

    cancelled = client.post("/api/jobs/cancel-all", json={})
    assert cancelled.status_code == 200 and cancelled.json()["cancelled"] == 1
    report = (tmp_path / "run_logs" / run_id[4:8] / run_id[8:10] / f"{run_id}.md").read_text(encoding="utf-8")
    assert "Run Status | Cancelled" in report
    assert "Cancelled by the user." in report


def test_batch_report_records_centroid_and_admin_names(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.run_logger.root = tmp_path / "run_logs"
    lon, lat = settings.region.center_lonlat
    geometry = mapping(Polygon([
        (lon, lat), (lon + .004, lat), (lon + .004, lat + .001),
        (lon + .001, lat + .001), (lon + .001, lat + .004), (lon, lat + .004),
    ]))
    seen = []
    def lookup(_data_dir, area):
        seen.append(area)
        return {
            "village": ["One", "Two"], "subdistrict": ["Sub"],
            "district": ["District"], "state": ["State"], "country": ["India"],
        }, []
    monkeypatch.setattr("terrapulse.boundaries.intersecting_admin_names", lookup)
    response = TestClient(app).post("/api/analysis-batches", json={
        "geometry": geometry, "start_year": 2020, "end_year": 2020,
    })
    assert response.status_code == 202
    report = app.state.run_logger._path(response.json()["run_id"]).read_text(encoding="utf-8")
    centroid = seen[0].centroid
    assert not centroid.equals(seen[0].representative_point())
    assert f"AOI centroid (latitude, longitude) | {centroid.y:.6f}, {centroid.x:.6f}" in report
    assert "[One, Two] / [Sub] / [District] / [State] / [India]" in report


def test_missing_admin_boundaries_do_not_prevent_batch_submission(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.run_logger.root = tmp_path / "run_logs"
    monkeypatch.setattr("terrapulse.boundaries.intersecting_admin_names", lambda *_args: (
        {"village": [], "subdistrict": [], "district": [], "state": [], "country": []},
        ["Village boundaries unavailable: source missing"],
    ))
    response = TestClient(app).post("/api/analysis-batches", json={
        "geometry": region_geom(settings), "start_year": 2020, "end_year": 2020,
    })
    assert response.status_code == 202
    report = app.state.run_logger._path(response.json()["run_id"]).read_text(encoding="utf-8")
    assert "[Unavailable] / [Unavailable] / [Unavailable] / [Unavailable] / [Unavailable]" in report
    assert "Village boundaries unavailable: source missing" in report


def test_location_failure_does_not_queue_batch(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.run_logger.root = tmp_path / "run_logs"
    def fail_lookup(*_args):
        raise RuntimeError("Unexpected lookup error")
    monkeypatch.setattr("terrapulse.boundaries.intersecting_admin_names", fail_lookup)
    response = TestClient(app, raise_server_exceptions=False).post("/api/analysis-batches", json={
        "geometry": region_geom(settings), "start_year": 2020, "end_year": 2020,
    })
    assert response.status_code == 500
    assert not app.state.db.q("SELECT id FROM analysis_batches")


def test_report_write_failure_after_queue_returns_batch_id(tmp_path, monkeypatch, caplog):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.run_logger.root = tmp_path / "run_logs"
    def fail_finish(*_args, **_kwargs):
        raise OSError("Report disk error")
    monkeypatch.setattr(app.state.run_logger, "finish_stage", fail_finish)
    response = TestClient(app).post("/api/analysis-batches", json={
        "geometry": region_geom(settings), "start_year": 2020, "end_year": 2020,
    })
    assert response.status_code == 202
    assert app.state.db.analysis_batch(response.json()["id"])
    assert "Could not finish validation stage for queued batch" in caplog.text


def test_logged_analysis_records_earth_engine_profiles(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from terrapulse.gee import _profile_call
    from terrapulse.run_logging import timed_operation

    settings = make_settings(tmp_path)
    app = create_app(settings, today=dt.date(2021, 1, 15))
    service = app.state.svc
    service.run_logger.root = tmp_path / "run_logs"
    run_id = service.run_logger.create({"type": "Polygon"}, 2020, 2020, {})
    service._active_run_id = run_id
    geometry = region_geom(settings)
    aid = "profiled-analysis"
    service.db.create_analysis(aid, aid, geometry, list(box(*settings.bounds_lonlat).bounds), 2020, 2020, "test")

    @contextmanager
    def profile_printing(destination):
        yield
        destination.write(" EECU·s PeakMem Count Description\n 0.125 1k 1 Test\n")

    ee = SimpleNamespace(EEException=RuntimeError, profilePrinting=profile_printing)

    def ensure_request(_geometry, _labels, progress, **_kwargs):
        progress("cache", 1, 1, "test retrieval")
        assert _profile_call(ee, "test discovery", lambda: 42) == 42
        with timed_operation("Raster download", "Network"):
            pass
        return {}

    monkeypatch.setattr(service.store, "ensure_request", ensure_request)
    monkeypatch.setattr("terrapulse.analysis.compute", lambda *_args: ({}, None))
    monkeypatch.setattr("terrapulse.analysis.metadata_doc", lambda *_args: {})
    service._run(aid)

    report = service.run_logger._path(run_id).read_text(encoding="utf-8")
    assert "| vegetation |" in report
    assert "test discovery" in report
    assert "Supplementary profiled GEE EECU-seconds (not authoritative) | 0.125" in report
    assert "| 1.1 | Raster download | Detail | Network | vegetation /" in report
    assert "| vegetation | Raster download | 1 |" in report


def test_health_config_and_status(world):
    c = world["client"]; assert c.get("/api/health").json() == {"status": "ok", "version": "0.1.0", "database": True, "store": True}
    cfg = c.get("/api/config").json()
    assert cfg["crs"] == "EPSG:7755" and cfg["default_basemap"] == "Light" and [b["id"] for b in cfg["basemaps"]] == ["Light", "osm", "satellite"]
    st = cfg["store"]; assert st["ready"] and st["months_done"] == 0 and st["by_year"]["2020"]["expected"] == 11
    assert cfg["classification"]["max_ndvi_threshold"] == 0.45 and cfg["nav_bounds"][0] < cfg["region_bounds"][0]

def test_dataset_metadata_uses_latest_indexed_scene(world, monkeypatch):
    monkeypatch.setattr("terrapulse.lulc_source.LULCProvider.latest_reference_year", lambda _self: 2025)
    response = world["client"].get("/api/datasets")
    assert response.status_code == 200
    datasets = response.json()["datasets"]
    imagery = next(dataset for dataset in datasets if dataset["id"] == world["S"].data_source.gee_collection)
    terrain = next(dataset for dataset in datasets if dataset["id"] == "google-gem-15-v1")
    rainfall = next(dataset for dataset in datasets if dataset["id"] == "open-meteo-era5-precipitation")
    temperature = next(dataset for dataset in datasets if dataset["id"] == "open-meteo-era5-land-temperature")
    soil_moisture = next(dataset for dataset in datasets if dataset["id"] == "open-meteo-era5-land-soil-moisture")
    assert imagery["name"] == "Sentinel-2 L2A"
    assert imagery["latest_data"] == max(scene.datetime.date() for scene in world["scenes"]).isoformat()
    assert terrain["name"] == "Google GEM-15 elevation model (15 m)"
    assert terrain["latest_data_label"] == "Static model (v1)"
    assert terrain["source"]["license"] == "CC-BY-4.0"
    assert terrain["source"]["vertical_datum"] == "EGM96 (EPSG:5773)"
    lulc = next(dataset for dataset in datasets if dataset["id"] == "projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS")
    assert lulc["latest_data"] == "2025-01-01"
    climate_status = world["app"].state.climatology.status()
    assert rainfall["name"].startswith("ERA5 precipitation")
    assert temperature["name"].startswith("ERA5-Land temperature")
    assert rainfall["latest_data"] == climate_status["sources"]["precipitation"]["available_through"]
    assert temperature["latest_data"] == climate_status["sources"]["temperature"]["available_through"]
    assert soil_moisture["name"].startswith("ERA5-Land soil moisture")
    assert soil_moisture["latest_data"] == climate_status["sources"]["soil_moisture"]["available_through"]


def test_land_cover_availability_failure_is_not_reported_as_cached_latest(tmp_path, monkeypatch):
    from terrapulse.lulc_source import LULCSourceError

    def unavailable(_provider):
        raise LULCSourceError("Earth Engine is unavailable")

    monkeypatch.setattr("terrapulse.lulc_source.LULCProvider.latest_reference_year", unavailable)
    client = TestClient(create_app(make_settings(tmp_path)))
    datasets = client.get("/api/datasets").json()["datasets"]
    lulc = next(dataset for dataset in datasets if dataset["id"] == "projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS")
    assert lulc["latest_data"] is None
    assert lulc["latest_data_label"] == "Availability unknown"

def test_location_search_returns_inside_and_outside_results(world, monkeypatch):
    S, c = world["S"], world["client"]
    expected = [
        {"name": "Inside", "lat": S.bounds_lonlat[1], "lon": S.bounds_lonlat[0], "inside_region": True},
        {"name": "Outside", "lat": 0, "lon": 0, "inside_region": False},
    ]
    seen = {}
    def fake_search(query, bounds):
        seen["query"], seen["bounds"] = query, bounds
        return expected
    monkeypatch.setattr("terrapulse.api.geocode_places", fake_search)
    response = c.get("/api/geocode", params={"q": "  test place  "})
    assert response.status_code == 200 and response.json() == {"results": expected}
    assert seen == {"query": "test place", "bounds": S.india_bounds_lonlat}
    assert c.get("/api/geocode", params={"q": "  "}).status_code == 422

def test_full_region_results_match_hand_calculation(world):
    S, grid = world["S"], world["grid"]; aid, a = run(world, region_geom(S)); assert a["status"] == "completed", a["error"]
    res = a["result"]; area = prepare(S, grid, region_geom(S)).area_km2
    assert res["aoi"]["area_km2"] == pytest.approx(area, rel=0.02) and not res["aoi"]["clipped_to_region"]
    m = {r["month"]: r for r in res["monthly"]}
    for lab in ("2020-01", "2020-02", "2020-04", "2020-06", "2020-07"):
        assert m[lab]["status"] == "valid" and m[lab]["vegetation_km2"] == pytest.approx(res["aoi"]["area_km2"], rel=0.03) and m[lab]["mean_valid_obs"] == pytest.approx(3.0, abs=0.05)
    assert m["2020-03"]["status"] == "no_imagery" and m["2020-03"]["vegetation_km2"] is None and m["2020-03"]["observed_pct"] == 0
    assert m["2020-03"]["status_reason"] == "No imagery was published for this period."
    assert m["2020-05"]["status"] == "all_invalid" and m["2020-05"]["vegetation_km2"] is None            # cloud-only month
    assert "cloud/quality masked" in m["2020-05"]["status_reason"]
    assert m["2020-09"]["status"] == "no_imagery" and m["2020-12"]["status"] == "not_downloaded"
    assert m["2020-09"]["status_reason"] == "No imagery was published for this period."
    ann = res["annual"][0]; assert ann["vegetation_months_mean"] == pytest.approx(5.0, abs=0.05) and ann["valid_months_mean"] == pytest.approx(5.0, abs=0.05)   # missing months NOT counted as non-veg
    assert ann["vegetation_seasons_mean"] == pytest.approx(3.0)
    assert ann["triple_seasons_km2"] == pytest.approx(res["aoi"]["area_km2"], rel=0.03)
    assert ann["no_season_km2"] == ann["single_season_km2"] == ann["double_seasons_km2"] == ann["all_year_km2"] == 0
    assert ann["no_data_km2"] == 0
    assert sum(ann[key] for key in ("no_season_km2", "single_season_km2", "double_seasons_km2", "triple_seasons_km2", "all_year_km2", "no_data_km2")) == pytest.approx(res["aoi"]["area_km2"], rel=0.03)
    s = {r["season"]: r for r in res["seasonal"]}
    assert s["WN"]["vegetation_share"] == pytest.approx(1.0) and s["WN"]["completeness_pct"] == pytest.approx(100, abs=1)
    assert s["WN"]["vegetation_km2"] == pytest.approx(res["aoi"]["area_km2"], rel=0.03)
    assert s["SM"]["completeness_pct"] == pytest.approx(33.3, abs=1) and s["MO"]["completeness_pct"] == pytest.approx(50, abs=1)       # 1 of 3 and 2 of 4 months valid
    assert s["PM"]["vegetation_km2"] is None and s["PM"]["completeness_pct"] == 0
    assert s["PM"]["status_reason"] == "Some imagery for this period has not been processed."
    assert res["coverage"]["months_expected"] == 12 and res["coverage"]["months_with_data"] == 6 and "2020-12" in res["coverage"]["months_not_downloaded"]

def test_polygon_clipping_and_area(world):
    S = world["S"]; w, s, e, n = S.bounds_lonlat; tri = mapping(Polygon([(w, s), ((w + e) / 2, s), (w, (s + n) / 2)]))
    aid, a = run(world, tri); full = run(world, region_geom(S))[1]["result"]["aoi"]["area_km2"]
    assert a["status"] == "completed" and a["result"]["aoi"]["area_km2"] == pytest.approx(full / 8, rel=0.1)
    boundary = S.load_india_boundary().boundary
    point = boundary.interpolate(0.5, normalized=True)
    to_grid = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
    to_lonlat = Transformer.from_crs(S.grid.crs, 4326, always_xy=True)
    x, y = to_grid.transform(point.x, point.y)
    buffered = Point(x, y).buffer(1000)
    crossing = transform_geometry(to_lonlat.transform, buffered)
    clipped = prepare(S, world["grid"], mapping(crossing))
    assert clipped.clipped and clipped.area_km2 < buffered.area / 1e6
    v = world["client"].post("/api/aoi/validate", json={"geometry": mapping(crossing)}).json()
    assert v["clipped_to_region"]

def test_rejections(world):
    c, S = world["client"], world["S"]; w, s, e, n = S.bounds_lonlat
    r = c.post("/api/analyses", json={"geometry": mapping(box(10, 10, 11, 11)), "start_year": 2020, "end_year": 2020}); assert r.status_code == 422 and "outside" in r.json()["detail"]["message"]
    bow = {"type": "Polygon", "coordinates": [[[w, s], [e, n], [e, s], [w, n], [w, s]]]}
    assert c.post("/api/aoi/validate", json={"geometry": bow}).status_code == 422
    g = region_geom(S)
    for y0, y1, msg in [(2021, 2020, "after"), (2019, 2020, "starts"), (2020, 2999, "future")]:
        r = c.post("/api/analyses", json={"geometry": g, "start_year": y0, "end_year": y1}); assert r.status_code == 422 and msg in r.json()["detail"]["message"], (y0, r.text)
    later = create_app(S, today=D(2023, 6, 1)); c2 = TestClient(later)                                # years are processed on demand
    later.state.svc.store.discover = lambda *_args: ([], [])
    r = c2.post("/api/analyses", json={"geometry": g, "start_year": 2022, "end_year": 2022}); assert r.status_code == 202
    later.state.svc.wait(r.json()["id"]); a2 = c2.get(f"/api/analyses/{r.json()['id']}").json()
    assert a2["status"] == "completed" and all(month["status"] == "no_imagery" for month in a2["result"]["monthly"])
    assert c.get("/api/analyses/nope").status_code == 404

def test_second_identical_request_is_reused_and_data_change_invalidates(world):
    c, S, db = world["client"], world["S"], world["db"]; g = region_geom(S)
    a1 = c.post("/api/analyses", json={"geometry": g, "start_year": 2020, "end_year": 2020}).json(); a2 = c.post("/api/analyses", json={"geometry": g, "start_year": 2020, "end_year": 2020}).json()
    assert a2["reused"] and a2["id"] == a1["id"]
    world["app"].state.svc.wait(a1["id"])
    product = db.list_cell_products(S.store_hash)[0]
    db.put_cell_product(product["grid_version"], product["cell_id"], product["month"], product["product_hash"],
                        product["status"], product["storage_path"], product["covered_pixels"],
                        product["valid_pixels"], json.loads(product["scene_ids"]), json.loads(product["warnings"]),
                        product["seconds"] or 0)
    a3 = c.post("/api/analyses", json={"geometry": g, "start_year": 2020, "end_year": 2020}).json(); assert not a3["reused"]
    world["app"].state.svc.wait(a3["id"])

def test_layers_and_previews(world):
    c, S = world["client"], world["S"]; aid, a = run(world, region_geom(S))
    cat = c.get(f"/api/analyses/{aid}/layers").json(); assert cat["months"] == ["2020-01", "2020-02", "2020-04", "2020-06", "2020-07"] or "2020-04" in cat["months"]
    assert cat["years"] == [2020] and cat["seasons"] == ["2020-WN", "2020-SM", "2020-MO", "2020-PM"]
    from PIL import Image
    for layer in ("class:2020-01", "season:2020-WN", "season:2020-SM", "annual:2020"):
        r = c.get(f"/api/analyses/{aid}/preview", params={"layer": layer}); assert r.status_code == 200 and r.content[:4] == b"\x89PNG", layer
        b = json.loads(r.headers["x-bounds"]); assert b[0][0] < b[1][0] and b[0][1] < b[1][1] and 23 < b[0][0] < 24.5 and 74 < b[0][1] < 75
        legend = json.loads(r.headers["x-legend"])
        assert legend["title"] and np.array(Image.open(io.BytesIO(r.content)))[..., 3].max() == 255
        if layer == "season:2020-WN": assert legend["type"] == "classes"
        if layer == "annual:2020":
            assert legend["type"] == "classes" and [item["label"] for item in legend["items"][:5]] == ["No season", "Single season", "Double seasons", "Triple seasons", "All year"]
    for bad in ("class:2020-03", "class:2020-09", "season:2020-PM", "weird:1"): assert c.get(f"/api/analyses/{aid}/preview", params={"layer": bad}).status_code == 404, bad
    tri = mapping(Polygon([(S.bounds_lonlat[0], S.bounds_lonlat[1]), (S.bounds_lonlat[2], S.bounds_lonlat[1]), (S.bounds_lonlat[0], S.bounds_lonlat[3])]))
    aid2, _ = run(world, tri); im = np.array(Image.open(io.BytesIO(c.get(f"/api/analyses/{aid2}/preview", params={"layer": "class:2020-01"}).content)))
    assert 0.2 < (im[..., 3] == 0).mean() < 0.8                                           # outside the polygon is transparent

def test_zip_export_contents_and_download(world):
    c, S = world["client"], world["S"]; aid, a = run(world, region_geom(S))
    assert c.get(f"/api/analyses/{aid}/download/zip").status_code == 409
    assert c.post(f"/api/analyses/{aid}/export").status_code == 202; world["app"].state.svc.wait(aid + "-x")
    st = c.get(f"/api/analyses/{aid}").json()["export"]; assert st["status"] == "ready", st
    r = c.get(f"/api/analyses/{aid}/download/zip"); assert r.status_code == 200 and f"terrapulse_{aid}_2020-2020.zip" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content)); names = z.namelist(); root = f"terrapulse_{aid}/"
    for n in ("monthly.csv", "seasonal.csv", "annual.csv", "metadata.json", "aoi.geojson", "rasters/annual_vegetation_seasons_2020.tif", "rasters/annual_vegetation_months_2020.tif", "rasters/annual_valid_months_2020.tif", "rasters/seasonal_vegetation_class_2020_WN.tif", "rasters/seasonal_vegetation_share_2020_WN.tif", "rasters/vegetation_class_2020-01.tif"):
        assert root + n in names, n
    assert root + "rasters/seasonal_vegetation_share_2020_PM.tif" not in names                    # no data -> no file, not an empty raster
    meta = json.loads(z.read(root + "metadata.json")); assert meta["settings"]["grid"]["crs"] == "EPSG:7755" and meta["settings"]["data_source"]["max_cloud_percent"] == S.data_source.max_cloud_percent
    assert {m["month"]: m["status"] for m in meta["stored_months"]}["2020-05"] == "all_invalid" and meta["definitions"]["vegetation"]
    with rasterio.MemoryFile(z.read(root + "rasters/annual_vegetation_months_2020.tif")) as mf, mf.open() as d:
        arr = d.read(1); assert d.crs.to_epsg() == 7755 and d.nodata == -1 and d.profile["tiled"] and np.median(arr[arr >= 0]) == 5
    with rasterio.MemoryFile(z.read(root + "rasters/annual_vegetation_seasons_2020.tif")) as mf, mf.open() as d:
        arr = d.read(1); assert d.nodata == 255 and np.median(arr[arr != 255]) == 3
    assert "month,status" in z.read(root + "monthly.csv").decode()
    assert c.get(f"/api/analyses/{aid}/download/monthly.csv").status_code == 200 and c.get(f"/api/analyses/{aid}/download/nope").status_code == 404

def test_uploads_use_region_validation(world):
    c, S = world["client"], world["S"]; gj = json.dumps({"type": "Feature", "properties": {}, "geometry": region_geom(S)}).encode()
    r = c.post("/api/aoi/upload", files={"file": ("a.geojson", gj)}); assert r.status_code == 200 and r.json()["area_km2"] > 1
    assert c.post("/api/aoi/upload", files={"file": ("a.txt", b"x")}).status_code == 415
    assert c.post("/api/aoi/upload", files={"file": ("a.geojson", b"0" * 6_000_000)}).status_code == 413
    far = json.dumps({"type": "Feature", "properties": {}, "geometry": mapping(box(10, 10, 11, 11))}).encode()
    assert c.post("/api/aoi/upload", files={"file": ("a.geojson", far)}).status_code == 422

def test_api_without_cache_accepts_on_demand_request(tmp_path):
    S = make_settings(tmp_path); app = create_app(S); c = TestClient(app); cfg = c.get("/api/config").json()
    assert cfg["store"]["ready"] is True and cfg["store"]["cached_cells"] == 0
    r = c.post("/api/analyses", json={"geometry": region_geom(S), "start_year": 2020, "end_year": 2020})
    assert r.status_code == 202 and app.state.db.job(r.json()["id"])["status"] == "queued"

def test_active_run_progress_visible_to_ui(world):
    db, c = world["db"], world["client"]
    db.create_analysis("active-job", "active-hash", {"type": "Polygon"}, [0, 0, 1, 1], 2020, 2020, "active-signature")
    db.claim_job("test-worker", "active-job")
    ar = c.get("/api/store/status").json()["active_run"]
    assert ar == {"kind": "analysis", "done": 0, "total": 0, "product": "vegetation"}
    db.finish_job("active-job", True)
    assert c.get("/api/store/status").json()["active_run"] is None

def test_spatial_cache_error_is_returned_without_retry(world, monkeypatch):
    message = "The AOI intersects too many grid cells for one request"

    def fail_request(*_args):
        raise SpatialCacheError(message)

    monkeypatch.setattr(world["store"], "ensure_request", fail_request)
    geometry = mapping(box(79.9995, 19.9995, 80.0005, 20.0005))
    response = world["client"].post("/api/analyses", json={"geometry": geometry, "start_year": 2020, "end_year": 2020})
    assert response.status_code == 202, response.text
    aid = response.json()["id"]

    assert world["app"].state.svc.run_one(job_id=aid)
    analysis = world["client"].get(f"/api/analyses/{aid}").json()
    assert analysis["status"] == "failed"
    assert analysis["error"] == message
    assert world["db"].job(aid)["status"] == "failed"
