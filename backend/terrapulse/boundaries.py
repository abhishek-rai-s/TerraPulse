"""India support and display outlines read from local GeoPackage files."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterator

from shapely import wkb
from shapely.geometry import shape, mapping
from shapely.ops import unary_union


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
