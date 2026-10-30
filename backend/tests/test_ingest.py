import datetime as dt, numpy as np, pytest, pystac, logging
from terrapulse.grid import build_grid
from terrapulse.ingest import *
from helpers import *

D = dt.date
def test_scene_ndvi_values_and_scl_masking(tmp_path):
    S = make_settings(tmp_path); g = build_grid(S)
    v, fp, vf = scene_ndvi(make_scene(tmp_path, "a", S, 2000, 4000, 4, D(2020, 1, 1)), g)
    assert fp == 1 and vf == 1 and np.allclose(v, 0.5, atol=1e-3)
    v, fp, vf = scene_ndvi(make_scene(tmp_path, "b", S, 2000, 4000, 9, D(2020, 1, 2)), g); assert fp == 1 and vf == 0 and np.isnan(v).all()   # cloud
    v, fp, vf = scene_ndvi(make_scene(tmp_path, "c", S, 2000, 4000, 5, D(2020, 1, 3)), g, valid_classes=(4,)); assert vf == 0               # class 5 excluded by config
    v, fp, vf = scene_ndvi(make_scene(tmp_path, "d", S, 2000, 4000, 5, D(2020, 1, 4)), g, valid_classes=(4, 5)); assert vf == 1

def test_partial_data_is_flagged(tmp_path):
    S = make_settings(tmp_path); g = build_grid(S)
    v, fp, vf = scene_ndvi(make_scene(tmp_path, "h", S, 2000, 4000, 4, D(2020, 1, 3), half=True), g)
    assert 0.3 < vf < 0.7 and np.isnan(v[:, -5:]).all() and np.isfinite(v[:, :5]).all()

def test_reprojects_utm_source_onto_epsg7755_grid(tmp_path):
    S = make_settings(tmp_path); g = build_grid(S)
    v, fp, vf = scene_ndvi(make_scene(tmp_path, "w", S, 2000, 4000, 4, D(2020, 1, 9)), g)
    assert g.crs == "EPSG:7755" and v.shape == (g.height, g.width) and np.nanmean(v) == pytest.approx(0.5, abs=1e-3) and fp == 1

def test_read_day_mosaics_same_day_and_survives_bad_asset(tmp_path):
    S = make_settings(tmp_path); g = build_grid(S)
    a = make_scene(tmp_path, "t1", S, 2000, 4000, 4, D(2020, 1, 5), half=True); b = make_scene(tmp_path, "t2", S, 2000, 4000, 4, D(2020, 1, 5))
    bad = SceneRef("bad", dt.datetime(2020, 1, 5, 5), 1, "/nope/r.tif", "/nope/n.tif", "/nope/s.tif", 1e-4, -0.1)
    v, log = read_day([a, b, bad], g, (4, 5, 6)); assert np.isfinite(v).all()
    assert {e["status"] for e in log} == {"ok", "failed"}
    v, log = read_day([bad], g, (4, 5, 6)); assert v is None

def test_no_gdal_warnings_when_reading(tmp_path, caplog):
    S = make_settings(tmp_path); g = build_grid(S)
    with caplog.at_level(logging.WARNING, logger="rasterio._err"): scene_ndvi(make_scene(tmp_path, "q", S, 2000, 4000, 4, D(2020, 1, 1)), g)
    assert "INIT_DEST" not in caplog.text

def test_retries_then_raises(tmp_path, monkeypatch):
    import time; monkeypatch.setattr(time, "sleep", lambda s: None); S = make_settings(tmp_path); g = build_grid(S)
    with pytest.raises(AssetError): read_aligned("/nope/x.tif", g, retries=2, backoff=0)

def _item(id_, with_scale=True, dtm=dt.datetime(2020, 5, 1, 10), keys=("red", "nir", "scl")):
    it = pystac.Item(id_, None, [14, 41, 14.1, 41.1], dtm, {"eo:cloud_cover": 3.0, "s2:processing_baseline": "05.00"})
    for k in keys:
        a = pystac.Asset(f"https://x/{id_}/{k}.tif")
        if with_scale and k in keys[:2]: a.extra_fields["raster:bands"] = [{"scale": 0.0001, "offset": -0.1}]
        it.add_asset(k, a)
    return it
class FakeSearch:
    def __init__(s, items): s._i = items
    def items(s): return iter(s._i)
class FakeClient:
    def __init__(s, items): s.items = items; s.kw = None
    def search(s, **kw): s.kw = kw; return FakeSearch(s.items)

def test_discover_dedupes_skips_unscaled_and_honours_config():
    c = FakeClient([_item("A"), _item("A"), _item("B", with_scale=False), _item("C", dtm=dt.datetime(2020, 4, 1))])
    scenes, skipped = discover((74, 23, 75, 24), D(2020, 4, 1), D(2020, 5, 31), client=c, max_cloud=35, collection="my-collection")
    assert [s.id for s in scenes] == ["C", "A"] and skipped[0]["id"] == "B" and "refusing to guess" in skipped[0]["reason"]
    assert c.kw["collections"] == ["my-collection"] and c.kw["query"] == {"eo:cloud_cover": {"lt": 35}} and c.kw["datetime"] == "2020-04-01/2020-05-31"
    c2 = FakeClient([_item("Z", keys=("B04", "B08", "SCL"))])
    assert discover((1, 1, 2, 2), D(2020, 1, 1), D(2020, 1, 31), client=c2, assets=("B04", "B08", "SCL"))[0][0].id == "Z"      # asset names are configurable
