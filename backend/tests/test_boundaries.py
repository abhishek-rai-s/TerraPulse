import json
import sqlite3
import struct

from fastapi.testclient import TestClient
from shapely import wkb
from shapely.geometry import box, mapping, shape

from terrapulse.api import create_app
from terrapulse.boundaries import iter_features
from helpers import make_settings


def _feature(geometry):
    return {"type": "Feature", "properties": {}, "geometry": mapping(geometry)}


def _write_collection(directory, filename, features):
    path = directory / filename
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT);
        CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT);
        CREATE TABLE boundaries (geom BLOB);
    """)
    connection.execute("INSERT INTO gpkg_contents VALUES ('boundaries', 'features')")
    connection.execute("INSERT INTO gpkg_geometry_columns VALUES ('boundaries', 'geom')")
    for feature in features:
        geom = shape(feature["geometry"])
        west, south, east, north = geom.bounds
        header = struct.pack("<2sBBi", b"GP", 0, 3, 4326)
        envelope = struct.pack("<4d", west, east, south, north)
        connection.execute("INSERT INTO boundaries VALUES (?)", (header + envelope + wkb.dumps(geom),))
    connection.commit()
    connection.close()


def test_iter_features_reads_geopackage_feature_table(tmp_path):
    feature = json.loads(json.dumps(_feature(box(74, 23, 75, 24))))
    _write_collection(tmp_path, "sample.gpkg", [feature])

    result = list(iter_features(tmp_path / "sample.gpkg"))
    assert len(result) == 1
    assert shape(result[0]["geometry"]).equals(shape(feature["geometry"]))


def test_boundary_tile_manifest_and_archive_support_range_requests(tmp_path):
    settings = make_settings(tmp_path)
    boundary_dir = settings.data_dir / "boundaries"
    tile_dir = boundary_dir / "tiles"
    tile_dir.mkdir(parents=True)
    version = "india-admin-0123456789abcdef"
    archive = b"pmtiles archive bytes"
    (tile_dir / f"{version}.pmtiles").write_bytes(archive)
    (boundary_dir / "manifest.json").write_text(json.dumps({
        "version": version,
        "archive": f"{version}.pmtiles",
        "layers": [{
            "id": "states",
            "min_zoom": 4,
            "max_zoom": 9,
            "fields": ["pc11_state_id", "state_name"],
            "key_fields": ["pc11_state_id"],
        }],
    }), encoding="utf-8")
    client = TestClient(create_app(settings))

    manifest_response = client.get("/api/boundaries/tiles/manifest")
    assert manifest_response.status_code == 200
    assert manifest_response.headers["cache-control"] == "no-cache"
    assert manifest_response.json()["url"] == f"/api/boundaries/tiles/{version}.pmtiles"

    range_response = client.get(
        manifest_response.json()["url"],
        headers={"Range": "bytes=0-5"},
    )
    assert range_response.status_code == 206
    assert range_response.content == archive[:6]
    assert range_response.headers["content-range"] == f"bytes 0-5/{len(archive)}"
    assert range_response.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_boundary_tile_api_rejects_missing_or_malformed_archives(tmp_path):
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))

    missing = client.get("/api/boundaries/tiles/manifest")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "boundary_tiles_not_built"
    assert client.get("/api/boundaries/tiles/../../secret.pmtiles").status_code == 404

    boundary_dir = settings.data_dir / "boundaries"
    tile_dir = boundary_dir / "tiles"
    tile_dir.mkdir(parents=True)
    version = "india-admin-0123456789abcdef"
    (tile_dir / f"{version}.pmtiles").write_bytes(b"placeholder")
    (boundary_dir / "manifest.json").write_text(json.dumps({
        "version": version,
        "archive": f"{version}.pmtiles",
        "layers": [{"id": "../unsafe", "min_zoom": 0, "max_zoom": 2, "fields": [], "key_fields": []}],
    }), encoding="utf-8")
    malformed = client.get("/api/boundaries/tiles/manifest")
    assert malformed.status_code == 503
    assert malformed.json()["detail"]["code"] == "boundary_tiles_unavailable"

    (boundary_dir / "manifest.json").write_text(json.dumps({
        "version": version,
        "archive": f"{version}.pmtiles",
        "layers": [{
            "id": "states",
            "min_zoom": 4,
            "max_zoom": 9,
            "fields": ["pc11_state_id", "state_name"],
            "key_fields": ["pc11_state_id"],
        }],
    }), encoding="utf-8")
    (tile_dir / f"{version}.pmtiles").unlink()
    missing_archive = client.get("/api/boundaries/tiles/manifest")
    assert missing_archive.status_code == 503
    assert missing_archive.json()["detail"]["code"] == "boundary_tiles_unavailable"
