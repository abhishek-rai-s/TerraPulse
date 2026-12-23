"""Tests for scripts/build_boundary_tiles.py: zooms, attributes, parent lookup, cache key, test builds."""
import gzip
import importlib.util
import json
import sys
from pathlib import Path

import geopandas as gpd
import pyogrio
import pytest
from fastapi.testclient import TestClient
from pmtiles.reader import MmapSource
from pmtiles.tile import deserialize_header
from shapely.geometry import box

from terrapulse.api import create_app
from helpers import make_settings

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_boundary_tiles.py"


@pytest.fixture
def builder(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("build_boundary_tiles_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)   # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "SOURCE_DIR", tmp_path / "Shapefiles")
    monkeypatch.setattr(module, "BOUNDARY_DIR", tmp_path / "boundaries")
    (tmp_path / "Shapefiles").mkdir()
    return module


def layer(builder, layer_id):
    return next(s for s in builder.LAYERS if s["id"] == layer_id)


def write_subdistricts(builder, rows):
    spec = layer(builder, "subdistricts")
    frame = gpd.GeoDataFrame(
        {"id": [r[0] for r in rows], "stcode": ["19"] * len(rows), "dtcode": ["1"] * len(rows),
         "sdcode": ["2"] * len(rows), "subdistric": [r[1] for r in rows], "district": [r[2] for r in rows],
         "State_Name": [r[3] for r in rows]},
        geometry=[r[4] for r in rows], crs="EPSG:4326")
    pyogrio.write_dataframe(frame, builder.SOURCE_DIR / spec["file"], layer=spec["source_layer"], driver="GPKG")


def write_villages(builder, rows):
    spec = layer(builder, "villages")
    frame = gpd.GeoDataFrame(
        {"id": [r[0] for r in rows], "village": [r[1] for r in rows], "vlcode": ["x"] * len(rows)},
        geometry=[r[2] for r in rows], crs="EPSG:4326")
    pyogrio.write_dataframe(frame, builder.SOURCE_DIR / spec["file"], layer=spec["source_layer"], driver="GPKG")


def test_zoom_ranges_stop_at_13_for_villages_and_subdistricts(builder):
    zooms = {s["id"]: (s["min_zoom"], s["max_zoom"]) for s in builder.LAYERS}
    assert zooms == {"country": (0, 9), "states": (0, 9), "districts": (6, 11),
                     "subdistricts": (8, 13), "villages": (10, 13)}
    assert builder.WRITE_OPTIONS["SIMPLIFICATION"] == 2
    assert builder.WRITE_OPTIONS["SIMPLIFICATION_MAX_ZOOM"] == 1


def test_parent_lookup_is_spatial_not_by_census_code(builder):
    write_subdistricts(builder, [
        (11, "West Sub", "D1", "S1", box(0, 0, 1, 1)),
        (12, "East Sub", "D1", "S1", box(1, 0, 2, 1)),
    ])
    lookup = builder.ParentLookup()
    result = lookup.lookup([
        box(0.1, 0.1, 0.2, 0.2),     # inside West
        box(1.5, 0.5, 1.6, 0.6),     # inside East
        box(0.8, 0.1, 1.1, 0.2),     # straddles; its representative point decides
        box(2.5, 0.5, 2.6, 0.6),     # outside both -> nearest (East)
    ])
    assert [r["parent_tp_id"] for r in result[:2]] == ["11", "12"]
    assert result[2]["parent_tp_id"] in ("11", "12")
    assert result[3]["parent_tp_id"] == "12"


def test_parent_names_file_is_normalised_and_keyed_by_subdistrict_tp_id(builder):
    write_subdistricts(builder, [
        (11, "Kharagpur - II", "Medinipur West", "West Bengal", box(0, 0, 1, 1)),
        (12, "Kharagpur - I", "Medinipur West", "West Bengal", box(1, 0, 2, 1)),
        (13, "Jaleswar", "Baleshwar", "Odisha", box(2, 0, 3, 1)),
    ])
    names = builder.parent_names()
    assert names["format"] == 1
    assert names["states"] == ["West Bengal", "Odisha"]
    assert names["districts"] == [["Medinipur West", 0], ["Baleshwar", 1]]
    assert names["subdistricts"] == {"11": ["Kharagpur - II", 0], "12": ["Kharagpur - I", 0], "13": ["Jaleswar", 1]}


def test_cache_key_covers_every_setting_that_changes_tiles(builder, monkeypatch):
    villages = layer(builder, "villages")
    base = builder.layer_key(villages, "src", "parent")
    assert builder.layer_key(villages, "src", "parent") == base
    assert builder.layer_key(villages, "src2", "parent") != base           # source changed
    assert builder.layer_key(villages, "src", "parent2") != base           # parent source changed
    assert builder.layer_key(villages, "src", "parent", builder.Area("t", box(0, 0, 1, 1))) != base
    assert builder.layer_key(dict(villages, max_zoom=12), "src", "parent") != base
    assert builder.layer_key(dict(villages, omit=()), "src", "parent") != base
    monkeypatch.setitem(builder.WRITE_OPTIONS, "SIMPLIFICATION_MAX_ZOOM", 2)
    assert builder.layer_key(villages, "src", "parent") != base
    monkeypatch.setitem(builder.WRITE_OPTIONS, "SIMPLIFICATION_MAX_ZOOM", 1)
    monkeypatch.setattr(builder, "GENERATOR_VERSION", "999")
    assert builder.layer_key(villages, "src", "parent") != base
    monkeypatch.setattr(builder, "GENERATOR_VERSION", "2")
    monkeypatch.setattr(builder.pyogrio, "__gdal_version_string__", "0.0.0")
    assert builder.layer_key(villages, "src", "parent") != base


def test_test_build_is_isolated_from_production_and_writes_names_file(builder, tmp_path):
    write_subdistricts(builder, [
        (11, "West Sub", "D1", "S1", box(87.0, 22.0, 87.2, 22.2)),
        (12, "Far Sub", "D2", "S1", box(80.0, 20.0, 80.2, 20.2)),
    ])
    write_villages(builder, [
        (101, "Inside", box(87.05, 22.05, 87.06, 22.06)),
        (102, "Also inside", box(87.10, 22.10, 87.11, 22.11)),
        (103, "Elsewhere", box(80.05, 20.05, 80.06, 20.06)),
    ])
    production = tmp_path / "boundaries"
    (production / "cache").mkdir(parents=True)
    (production / "manifest.json").write_text('{"sentinel": true}', encoding="utf-8")
    before = sorted(p.name for p in production.rglob("*"))

    area = builder.resolve_area(None, "86.9,21.9,87.3,22.3")
    paths = builder.build(builder.resolve_layers(["subdistricts", "villages"]), False, area)

    assert (production / "manifest.json").read_text(encoding="utf-8") == '{"sentinel": true}'
    assert paths.boundary_dir == production / "test-builds" / area.slug
    assert sorted(p.name for p in production.rglob("*") if "test-builds" not in p.parts) == before
    manifest = json.loads((paths.active_manifest).read_text(encoding="utf-8"))
    assert manifest["test_area"] == area.slug
    assert manifest["parent_names"] == f"{manifest['version']}.parents.json"
    layers = {l["id"]: l for l in manifest["layers"]}
    assert layers["villages"]["feature_count"] == 2                   # only the area's villages
    assert layers["villages"]["fields"] == ["town_village_name", "parent_tp_id", "tp_id"]
    assert (layers["villages"]["min_zoom"], layers["villages"]["max_zoom"]) == (10, 13)
    names = json.loads((paths.tiles / manifest["parent_names"]).read_text(encoding="utf-8"))
    assert names["subdistricts"]["11"] == ["West Sub", 0]

    archive = paths.tiles / manifest["archive"]
    with archive.open("rb") as handle:
        get_bytes = MmapSource(handle)
        header = deserialize_header(get_bytes(0, 127))
        meta = json.loads(gzip.decompress(get_bytes(header["metadata_offset"], header["metadata_length"])))
    assert (header["min_zoom"], header["max_zoom"]) == (8, 13)
    assert {l["id"]: (l["minzoom"], l["maxzoom"]) for l in meta["vector_layers"]} == {"subdistricts": (8, 13), "villages": (10, 13)}
    # Read the deepest zoom back with GDAL: every village is there with its parent.
    tiles = pyogrio.read_dataframe(archive, layer="villages", ZOOM_LEVEL=13, read_geometry=False)
    found = tiles.drop_duplicates("tp_id").set_index("tp_id")
    assert sorted(found.index) == ["101", "102"]
    assert set(found["parent_tp_id"]) == {"11"}
    assert "vlcode" not in tiles.columns and "subdistrict_name" not in tiles.columns


def test_prune_is_opt_in_and_refused_for_test_builds(builder):
    with pytest.raises(builder.BuildError):
        builder.build(builder.LAYERS, False, builder.Area("t", box(0, 0, 1, 1)), do_prune=True)


def test_deploy_set_holds_only_the_active_set_and_optional_rollback(builder, tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("boundary_deploy_set_under_test", SCRIPT.with_name("boundary_deploy_set.py"))
    deploy = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, deploy)
    spec.loader.exec_module(deploy)
    b = tmp_path / "data" / "boundaries"
    for d in ("tiles", "manifests", "cache", "test-builds/state-x/tiles"):
        (b / d).mkdir(parents=True)
    new, old, other = "india-admin-" + "a" * 16, "india-admin-" + "b" * 16, "india-admin-" + "c" * 16
    layers = [{"id": "villages", "min_zoom": 10, "max_zoom": 13, "fields": ["tp_id"], "key_fields": ["id"]}]
    for v, names in ((new, True), (old, False), (other, False)):
        m = {"version": v, "archive": f"{v}.pmtiles", "layers": layers, **({"parent_names": f"{v}.parents.json"} if names else {})}
        (b / "manifests" / f"{v}.json").write_text(json.dumps(m), encoding="utf-8")
        (b / "tiles" / f"{v}.pmtiles").write_bytes(b"x")
        if names:
            (b / "tiles" / f"{v}.parents.json").write_text("{}", encoding="utf-8")
    (b / "manifest.json").write_text((b / "manifests" / f"{new}.json").read_text(encoding="utf-8"), encoding="utf-8")
    for junk in ("cache/villages-1.pmtiles", "tiles/x.pmtiles.partial", "test-builds/state-x/tiles/t.pmtiles"):
        (b / junk).write_bytes(b"junk")

    version, files = deploy.plan(b, None)
    assert version == new
    assert sorted(rel for _, rel in files) == sorted([
        "manifest.json", f"manifests/{new}.json", f"tiles/{new}.pmtiles", f"tiles/{new}.parents.json"])
    _, with_rollback = deploy.plan(b, old)
    assert sorted(rel for _, rel in with_rollback if old in rel) == [f"manifests/{old}.json", f"tiles/{old}.pmtiles"]
    assert not any(other in rel or "cache" in rel or "partial" in rel or "test-builds" in rel for _, rel in with_rollback)
    with pytest.raises(deploy.DeployError):
        deploy.plan(b, new)


def test_archive_ranges_are_exact_uncompressed_and_head_works(tmp_path):
    settings = make_settings(tmp_path)
    tile_dir = settings.data_dir / "boundaries" / "tiles"
    tile_dir.mkdir(parents=True)
    version = "india-admin-0123456789abcdef"
    archive = bytes(range(256)) * 40          # 10,240 bytes
    (tile_dir / f"{version}.pmtiles").write_bytes(archive)
    client = TestClient(create_app(settings))
    url = f"/api/boundaries/tiles/{version}.pmtiles"
    size = len(archive)
    for header, start, end in (("bytes=0-16", 0, 16), ("bytes=5000-5999", 5000, 5999),
                               ("bytes=-100", size - 100, size - 1), (f"bytes={size - 10}-", size - 10, size - 1)):
        response = client.get(url, headers={"Range": header, "Accept-Encoding": "gzip, br"})
        assert response.status_code == 206, header
        assert response.headers["content-range"] == f"bytes {start}-{end}/{size}"
        assert int(response.headers["content-length"]) == end - start + 1
        assert response.content == archive[start:end + 1]
        assert "content-encoding" not in response.headers      # never compressed: it would break ranges
    beyond = client.get(url, headers={"Range": f"bytes={size + 1}-{size + 5}"})
    assert beyond.status_code == 416
    assert beyond.headers["content-range"] == f"bytes */{size}"
    head = client.head(url)
    assert head.status_code == 200
    assert head.headers["accept-ranges"] == "bytes"
    assert int(head.headers["content-length"]) == size
    assert head.content == b""


def test_parent_names_route_and_manifest_validation(tmp_path):
    settings = make_settings(tmp_path)
    boundary_dir = settings.data_dir / "boundaries"
    tile_dir = boundary_dir / "tiles"
    tile_dir.mkdir(parents=True)
    version = "india-admin-0123456789abcdef"
    (tile_dir / f"{version}.pmtiles").write_bytes(b"archive")
    names = {"format": 1, "states": ["S"], "districts": [["D", 0]], "subdistricts": {"7": ["Sub", 0]}}
    (tile_dir / f"{version}.parents.json").write_text(json.dumps(names), encoding="utf-8")
    manifest = {"version": version, "archive": f"{version}.pmtiles", "parent_names": f"{version}.parents.json",
                "layers": [{"id": "villages", "min_zoom": 10, "max_zoom": 13, "fields": ["tp_id"], "key_fields": ["id"]}]}
    (boundary_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    client = TestClient(create_app(settings))

    served = client.get("/api/boundaries/tiles/manifest").json()
    assert served["parent_names_url"] == f"/api/boundaries/tiles/{version}.parents.json"
    response = client.get(served["parent_names_url"])
    assert response.status_code == 200
    assert response.json() == names
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/api/boundaries/tiles/india-admin-ffffffffffffffff.parents.json").status_code == 404

    (boundary_dir / "manifest.json").write_text(json.dumps(dict(manifest, parent_names="other.json")), encoding="utf-8")
    assert client.get("/api/boundaries/tiles/manifest").status_code == 503
    (boundary_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tile_dir / f"{version}.parents.json").unlink()
    assert client.get("/api/boundaries/tiles/manifest").status_code == 503
