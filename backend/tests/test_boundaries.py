import json
import sqlite3
import struct

from fastapi.testclient import TestClient
from shapely import wkb
from shapely.geometry import box, mapping, shape

from terrapulse.api import create_app
from terrapulse.boundaries import FILES, iter_features, load_layers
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


def test_load_layers_filters_to_viewport_and_includes_levels_by_zoom(tmp_path):
    shapefiles = tmp_path / "Shapefiles"
    shapefiles.mkdir()
    inside = _feature(box(74, 23, 75, 24))
    outside = _feature(box(80, 30, 81, 31))
    for filename in FILES.values():
        _write_collection(shapefiles, filename, [inside, outside])

    layers = load_layers(tmp_path, (73.5, 22.5, 75.5, 24.5), 11)

    assert [layer["id"] for layer in layers] == ["states", "districts", "subdistricts", "villages"]
    assert all(len(layer["features"]["features"]) == 1 for layer in layers)
    assert layers[0]["features"]["features"][0]["properties"] == {}

    assert [layer["id"] for layer in load_layers(tmp_path, (73.5, 22.5, 75.5, 24.5), 8)] == [
        "states", "districts", "subdistricts",
    ]


def test_spatial_index_rebuilds_when_source_file_changes(tmp_path):
    shapefiles = tmp_path / "Shapefiles"
    shapefiles.mkdir()
    for level, filename in FILES.items():
        features = [_feature(box(74, 23, 75, 24))] if level == "states" else []
        _write_collection(shapefiles, filename, features)

    before = load_layers(tmp_path, (73.5, 22.5, 75.5, 24.5), 4)
    _write_collection(shapefiles, FILES["states"], [
        _feature(box(74, 23, 75, 24)),
        _feature(box(74.2, 23.2, 74.4, 23.4)),
    ])
    after = load_layers(tmp_path, (73.5, 22.5, 75.5, 24.5), 4)

    assert len(before[0]["features"]["features"]) == 1
    assert len(after[0]["features"]["features"]) == 2


def test_boundaries_api_serves_local_layers_and_validates_bounds(tmp_path):
    settings = make_settings(tmp_path)
    shapefiles = settings.data_dir / "Shapefiles"
    shapefiles.mkdir()
    for filename in FILES.values():
        _write_collection(shapefiles, filename, [_feature(box(74, 23, 75, 24))])
    client = TestClient(create_app(settings))

    response = client.get("/api/boundaries", params={
        "west": 73.5, "south": 22.5, "east": 75.5, "north": 24.5, "zoom": 11,
    })
    assert response.status_code == 200
    assert [layer["id"] for layer in response.json()["layers"]] == [
        "states", "districts", "subdistricts", "villages",
    ]
    assert client.get("/api/boundaries", params={
        "west": 75, "south": 22.5, "east": 73.5, "north": 24.5, "zoom": 8,
    }).status_code == 422
