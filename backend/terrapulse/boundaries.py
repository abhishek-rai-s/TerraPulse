"""Viewport-filtered administrative boundary layers from local GeoPackage files."""
from __future__ import annotations

import math
import sqlite3
import threading
import zlib
from contextlib import closing
from pathlib import Path
from typing import Iterator

from shapely import wkb
from shapely.geometry import box, shape, mapping
from shapely.ops import unary_union


FILES = {
    "states": "INDIA_STATES.gpkg",
    "districts": "INDIA_DISTRICTS.gpkg",
    "subdistricts": "INDIA_SUB_DISTRICTS.gpkg",
    "villages": "INDIA_VILLAGES.gpkg",
}
INDEX_NAME = ".terrapulse-boundaries.sqlite3"
_INDEX_LOCK = threading.Lock()
_INDIA_GEOMETRY_CACHE = {}
_DISPLAY_GEOMETRY_CACHE = {}


class BoundaryDataError(ValueError):
    pass


def load_india_geometry(boundary_path: Path):
    """Load the authoritative national support outline from the bundled states GeoPackage."""
    path = Path(boundary_path)
    try:
        key = (str(path.resolve()), path.stat().st_mtime_ns)
        if key not in _INDIA_GEOMETRY_CACHE:
            _INDIA_GEOMETRY_CACHE.clear()
            _INDIA_GEOMETRY_CACHE[key] = unary_union([shape(f["geometry"]) for f in iter_features(path)])
        return _INDIA_GEOMETRY_CACHE[key]
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise BoundaryDataError(f"Could not load India support boundary from {path.name}") from exc


def load_india_display_geometry(data_dir: Path, fallback_path: Path):
    """Load the display outline, preferring the dedicated country GeoPackage."""
    path = Path(data_dir) / "Shapefiles" / "INDIA_COUNTRY.gpkg"
    if not path.is_file():
        path = Path(fallback_path)
    try:
        key = (str(path.resolve()), path.stat().st_mtime_ns)
        if key not in _DISPLAY_GEOMETRY_CACHE:
            _DISPLAY_GEOMETRY_CACHE.clear()
            _DISPLAY_GEOMETRY_CACHE[key] = unary_union([shape(f["geometry"]) for f in iter_features(path)])
        return _DISPLAY_GEOMETRY_CACHE[key]
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise BoundaryDataError(f"Could not load India display boundary from {path.name}") from exc


def iter_features(path: Path) -> Iterator[dict]:
    """Stream geometries from a GeoPackage feature table."""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        row = connection.execute(
            "SELECT c.table_name, g.column_name FROM gpkg_contents c "
            "JOIN gpkg_geometry_columns g ON g.table_name = c.table_name "
            "WHERE c.data_type = 'features' ORDER BY c.table_name LIMIT 1"
        ).fetchone()
        if not row:
            raise ValueError("GeoPackage has no feature table")
        table, geometry_column = row
        sql = f'SELECT "{geometry_column}" FROM "{table}" WHERE "{geometry_column}" IS NOT NULL'
        envelope_sizes = (0, 32, 48, 48, 64, 0, 0, 0)
        for (blob,) in connection.execute(sql):
            if blob[:2] != b"GP":
                raise ValueError("Invalid GeoPackage geometry header")
            offset = 8 + envelope_sizes[(blob[3] >> 1) & 7]
            geom = wkb.loads(blob[offset:])
            yield {"type": "Feature", "properties": {}, "geometry": mapping(geom)}


def _coordinate_bounds(coordinates) -> tuple[float, float, float, float] | None:
    stack = [coordinates]
    west = south = float("inf")
    east = north = float("-inf")
    found = False
    while stack:
        item = stack.pop()
        if not isinstance(item, (list, tuple)) or not item:
            continue
        if isinstance(item[0], (int, float)):
            if len(item) < 2:
                continue
            west = min(west, item[0])
            south = min(south, item[1])
            east = max(east, item[0])
            north = max(north, item[1])
            found = True
        else:
            stack.extend(item)
    return (west, south, east, north) if found else None


def _tolerance(zoom: int) -> float:
    # GeoJSON boundary coordinates are WGS84 degrees. Keep simplification
    # below one quarter of a Leaflet world-map pixel so shared borders do not
    # visibly drift from their source geometry at normal viewing zooms.
    return min(0.02, 90 / (256 * 2 ** zoom))


def _snap_bounds(bounds: tuple[float, float, float, float], zoom: int) -> tuple[float, float, float, float]:
    step = 2 if zoom < 5 else 0.5 if zoom < 7 else 0.1 if zoom < 9 else 0.05 if zoom < 11 else 0.02 if zoom < 13 else 0.01
    west, south, east, north = bounds
    return (
        math.floor(west / step) * step,
        math.floor(south / step) * step,
        math.ceil(east / step) * step,
        math.ceil(north / step) * step,
    )


def _connect_index(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=60)
    connection.execute("PRAGMA busy_timeout = 60000")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS boundary_sources (
            source TEXT PRIMARY KEY,
            source_size INTEGER NOT NULL,
            source_mtime_ns INTEGER NOT NULL,
            feature_count INTEGER NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS boundary_features (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            geometry BLOB NOT NULL
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS boundary_features_source ON boundary_features(source)")
    connection.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS boundary_bounds
        USING rtree(id, minx, maxx, miny, maxy)
    """)
    return connection


def _ensure_index(connection: sqlite3.Connection, data_dir: Path, level: str) -> None:
    path = data_dir / "Shapefiles" / FILES[level]
    if not path.is_file():
        raise BoundaryDataError(f"Administrative boundary file is missing: {path.name}")
    stat = path.stat()
    existing = connection.execute(
        "SELECT source_size, source_mtime_ns FROM boundary_sources WHERE source = ?", (level,),
    ).fetchone()
    if existing == (stat.st_size, stat.st_mtime_ns):
        return

    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "DELETE FROM boundary_bounds WHERE id IN (SELECT id FROM boundary_features WHERE source = ?)",
            (level,),
        )
        connection.execute("DELETE FROM boundary_features WHERE source = ?", (level,))
        feature_count = 0
        for feature in iter_features(path):
            geometry = feature.get("geometry")
            if not geometry:
                continue
            geom = shape(geometry)
            if geom.is_empty:
                continue
            west, south, east, north = geom.bounds
            cursor = connection.execute(
                "INSERT INTO boundary_features(source, geometry) VALUES (?, ?)",
                (level, zlib.compress(wkb.dumps(geom), level=3)),
            )
            connection.execute(
                "INSERT INTO boundary_bounds(id, minx, maxx, miny, maxy) VALUES (?, ?, ?, ?, ?)",
                (cursor.lastrowid, west, east, south, north),
            )
            feature_count += 1
        connection.execute(
            """
            INSERT INTO boundary_sources(source, source_size, source_mtime_ns, feature_count)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                source_size = excluded.source_size,
                source_mtime_ns = excluded.source_mtime_ns,
                feature_count = excluded.feature_count
            """,
            (level, stat.st_size, stat.st_mtime_ns, feature_count),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _visible_features(connection: sqlite3.Connection, level: str, viewport, tolerance: float) -> list[dict]:
    west, south, east, north = viewport.bounds
    candidates = connection.execute(
        """
        SELECT f.geometry FROM boundary_bounds AS b
        JOIN boundary_features AS f ON f.id = b.id
        WHERE f.source = ?
          AND b.minx <= ? AND b.maxx >= ?
          AND b.miny <= ? AND b.maxy >= ?
        """,
        (level, east, west, north, south),
    )
    features = []
    for (stored_geometry,) in candidates:
        geom = wkb.loads(zlib.decompress(stored_geometry))
        if not geom.intersects(viewport):
            continue
        boundary = geom.boundary.intersection(viewport).simplify(tolerance, preserve_topology=True)
        if not boundary.is_empty:
            features.append({"type": "Feature", "properties": {}, "geometry": mapping(boundary)})
    return features


def load_layers(data_dir: Path, bounds: tuple[float, float, float, float], zoom: int) -> list[dict]:
    west, south, east, north = _snap_bounds(bounds, zoom)
    viewport = box(west, south, east, north)
    levels = ["states"]
    if zoom >= 5:
        levels.append("districts")
    if zoom >= 7:
        levels.append("subdistricts")
    if zoom >= 11:
        levels.append("villages")

    index_path = data_dir / "Shapefiles" / INDEX_NAME
    result = []
    try:
        with _INDEX_LOCK, closing(_connect_index(index_path)) as connection:
            for level in levels:
                _ensure_index(connection, data_dir, level)
                features = _visible_features(connection, level, viewport, _tolerance(zoom))
                result.append({"id": level, "features": {"type": "FeatureCollection", "features": features}})
    except BoundaryDataError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise BoundaryDataError("Could not build or query the administrative boundary spatial index") from exc
    return result
