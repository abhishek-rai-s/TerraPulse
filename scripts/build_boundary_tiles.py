#!/usr/bin/env python3
"""Build vector tiles (PMTiles) for all boundary GeoPackages in data/Shapefiles.

Re-run after changing any source file. Each layer is cached by a key covering its
source file and every setting that affects its tiles, so only changed layers are
rebuilt; the merged archive and the active manifest are then replaced. Originals
are never modified, and nothing is deleted unless --prune is given.

Test builds (--state or --bbox) only include features in that area and write to
data/boundaries/test-builds/<area>/, never to the active manifest or production caches.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime as dt
import gzip
import hashlib
import heapq
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyogrio
import shapely
from pmtiles.reader import MmapSource, all_tiles
from pmtiles.tile import Compression, TileType, deserialize_header, zxy_to_tileid
from pmtiles.writer import Writer
from pyogrio.raw import write_arrow


ROOT = Path(__file__).resolve().parents[1]


def _data_dir() -> Path:
    """Same resolution as the app (terrapulse.settings): DATA_DIR (environment or .env), else [paths] data_dir."""
    import tomllib
    value = os.getenv("DATA_DIR")
    env_file = ROOT / ".env"
    if not value and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, raw = line.strip().partition("=")
            if sep and key.strip() == "DATA_DIR":
                value = raw.strip().strip("\"'")
    if not value:
        value = tomllib.loads((ROOT / "config" / "settings.toml").read_text(encoding="utf-8"))["paths"]["data_dir"]
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


SOURCE_DIR = ROOT / "data" / "Shapefiles"   # bundled source GeoPackages (inputs, not affected by DATA_DIR)
BOUNDARY_DIR = _data_dir() / "boundaries"   # where the app reads tiles (boundary_tiles.py)
# Bump when the builder's output changes for the same inputs and settings.
GENERATOR_VERSION = "2"
CHUNK_SIZE = 5000
KEEP_VERSIONS = 2

# GDAL PMTiles writer options; part of every layer's cache key.
# SIMPLIFICATION applies at every zoom except the layer's deepest, where SIMPLIFICATION_MAX_ZOOM
# applies instead. Both are tolerances in tile units (EXTENT 4096), not zoom levels.
# Tiles over MAX_SIZE bytes get reduced precision or dropped features (see verify in docs).
WRITE_OPTIONS = {"SIMPLIFICATION": 2, "SIMPLIFICATION_MAX_ZOOM": 1, "MAX_SIZE": 1_000_000, "MAX_FEATURES": 500_000}

# "fields" are read from the source; "omit" are read (e.g. to build tp_id) but not written to tiles.
LAYERS = (
    {"id": "country", "file": "INDIA_COUNTRY.gpkg", "source_layer": "INDIA_COUNTRY",
     "fields": ("id", "ct_name"), "rename": {"ct_name": "country_name"},
     "key_fields": ("id",), "bbox": True, "min_zoom": 0, "max_zoom": 9},

    {"id": "states", "file": "INDIA_STATES.gpkg", "source_layer": "INDIA_STATES",
     "fields": ("id", "stcode", "state_name"),
     "key_fields": ("id",), "bbox": True, "min_zoom": 0, "max_zoom": 9},

    {"id": "districts", "file": "INDIA_DISTRICTS.gpkg", "source_layer": "INDIA_DISTRICTS",
     "fields": ("id", "stcode", "dtcode", "district", "state_name"),
     "rename": {"district": "district_name"},
     "key_fields": ("id",), "bbox": True, "min_zoom": 6, "max_zoom": 11},

    {"id": "subdistricts", "file": "INDIA_SUB_DISTRICTS.gpkg", "source_layer": "INDIA_SUB_DISTRICTS",
     "fields": ("id", "stcode", "dtcode", "sdcode", "subdistric", "district", "State_Name"),
     "rename": {"subdistric": "subdistrict_name", "district": "district_name", "State_Name": "state_name"},
     "key_fields": ("id",), "bbox": True, "min_zoom": 8, "max_zoom": 13},

    # Villages carry only their name and their sub-district's tp_id; the popup looks the parent
    # names up in the archive's small <version>.parents.json instead of repeating them per village.
    {"id": "villages", "file": "INDIA_VILLAGES.gpkg", "source_layer": "INDIA_VILLAGES",
     "fields": ("id", "village"), "omit": ("id",),
     "rename": {"village": "town_village_name"},
     "key_fields": ("id",),
     "parents": True,
     "min_zoom": 10, "max_zoom": 13},
)

# Village codes (Census 2011) do not match the sub-district codes, so each village's
# sub-district is found spatially from its representative point.
PARENT_SOURCE = ("INDIA_SUB_DISTRICTS.gpkg", "INDIA_SUB_DISTRICTS")
PARENT_KEY = "id"                     # the sub-district layer's key field, so parent_tp_id == its tp_id
PARENT_FIELD = "parent_tp_id"
PARENT_NAME_FIELDS = ("subdistric", "district", "State_Name")
PARENT_NAMES_FORMAT = 1

# Full polygon extent, so clients can zoom to a shape even when tiles only hold clipped pieces.
BBOX_FIELDS = ("bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy")


@dataclass(frozen=True)
class Area:
    """Test-build filter: only features intersecting `geometry` (EPSG:4326) are built."""
    slug: str
    geometry: object

    @property
    def key(self) -> str:
        return f"{self.slug}:{hashlib.sha256(shapely.to_wkb(self.geometry)).hexdigest()[:16]}"


@dataclass(frozen=True)
class Paths:
    boundary_dir: Path
    production: bool

    @property
    def tiles(self) -> Path: return self.boundary_dir / "tiles"
    @property
    def manifests(self) -> Path: return self.boundary_dir / "manifests"
    @property
    def cache(self) -> Path: return self.boundary_dir / "cache"
    @property
    def active_manifest(self) -> Path: return self.boundary_dir / "manifest.json"


def production_paths() -> Paths:
    return Paths(BOUNDARY_DIR, production=True)


def test_paths(area: Area) -> Paths:
    return Paths(BOUNDARY_DIR / "test-builds" / area.slug, production=False)


def key_value(value) -> str:
    """tp_id text for one key value; shared by tiles and the parent lookup so they always agree."""
    value = json_value(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


class ParentLookup:
    def __init__(self) -> None:
        source = SOURCE_DIR / PARENT_SOURCE[0]
        log(f"Loading {source.name} for village parents")
        frame = pyogrio.read_dataframe(source, layer=PARENT_SOURCE[1], columns=[PARENT_KEY])
        if frame.crs is not None and frame.crs.to_epsg() != 4326:
            frame = frame.to_crs("EPSG:4326")
        geometries = shapely.make_valid(list(frame.geometry.array))
        self.tree = shapely.STRtree(geometries)
        self.ids = [key_value(v) for v in frame[PARENT_KEY].tolist()]

    def lookup(self, geometries: list) -> list[dict]:
        points = shapely.point_on_surface(geometries)
        match: dict[int, int] = {}
        for point_index, tree_index in zip(*self.tree.query(points, predicate="within")):
            match.setdefault(int(point_index), int(tree_index))
        missing = [i for i in range(len(points)) if i not in match]
        if missing:
            for point_index, tree_index in zip(*self.tree.query_nearest(points[missing])):
                match.setdefault(missing[int(point_index)], int(tree_index))
        return [{PARENT_FIELD: self.ids[match[i]] if i in match else None} for i in range(len(points))]


def parent_names() -> dict:
    """Sub-district tp_id -> names, normalised so each district and state name is stored once.

    {"format": 1, "states": [name], "districts": [[name, state_index]],
     "subdistricts": {tp_id: [name, district_index]}}
    """
    source = SOURCE_DIR / PARENT_SOURCE[0]
    frame = pyogrio.read_dataframe(source, layer=PARENT_SOURCE[1],
                                   columns=[PARENT_KEY, *PARENT_NAME_FIELDS], read_geometry=False)
    states: dict = {}
    districts: dict = {}
    subdistricts: dict = {}
    for key, sub, district, state in frame[[PARENT_KEY, *PARENT_NAME_FIELDS]].itertuples(index=False, name=None):
        state = json_value(state)
        s = states.setdefault(state, len(states))
        d = districts.setdefault((json_value(district), s), len(districts))
        subdistricts[key_value(key)] = [json_value(sub), d]
    return {
        "format": PARENT_NAMES_FORMAT,
        "states": list(states),
        "districts": [list(pair) for pair in districts],
        "subdistricts": subdistricts,
    }


class BuildError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, flush=True)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def layer_key(spec: dict, checksum: str, parent_checksum: str | None = None, area: Area | None = None) -> str:
    """Cache key: everything that changes a layer's tiles."""
    settings = json.dumps(
        {k: spec[k] for k in ("fields", "key_fields", "min_zoom", "max_zoom")}
        | {"rename": spec.get("rename", {}), "omit": spec.get("omit", ()),
           "write": WRITE_OPTIONS, "gdal": pyogrio.__gdal_version_string__}
        | ({"parents": [PARENT_SOURCE[0], PARENT_KEY, parent_checksum]} if spec.get("parents") else {})
        | ({"bbox": 1} if spec.get("bbox") else {})
        | ({"area": area.key} if area else {}),
        sort_keys=True, default=list,
    )
    return hashlib.sha256(f"{GENERATOR_VERSION}|{settings}|{checksum}".encode()).hexdigest()[:16]


def out_name(spec: dict, name: str) -> str:
    return spec.get("rename", {}).get(name, name)


def json_value(value):
    if value is None:
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def polygonal(geometry):
    if geometry is None or geometry.is_empty:
        return None
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    if geometry.geom_type == "GeometryCollection":
        parts = [p for p in (polygonal(g) for g in geometry.geoms) if p is not None]
        return shapely.union_all(parts) if parts else None
    return None


def output_fields(spec: dict) -> list[str]:
    omit = set(spec.get("omit", ()))
    return ([out_name(spec, f) for f in spec["fields"] if f not in omit]
            + ([PARENT_FIELD] if spec.get("parents") else [])
            + (list(BBOX_FIELDS) if spec.get("bbox") else []) + ["tp_id"])


def write_layer_tiles(spec: dict, output: Path, area: Area | None = None) -> dict:
    source = SOURCE_DIR / spec["file"]
    try:
        info = pyogrio.read_info(source, layer=spec["source_layer"])
    except Exception as exc:
        raise BuildError(f"Could not read {source.name}: {exc}") from exc
    missing = sorted(set(spec["fields"]) - set(info["fields"].tolist()))
    if missing:
        raise BuildError(f"{source.name} is missing field(s): {', '.join(missing)}")
    if not info.get("crs"):
        raise BuildError(f"{source.name} has no declared CRS")
    if info.get("geometry_type") not in ("Polygon", "MultiPolygon"):
        raise BuildError(f"{source.name} has unexpected geometry type {info.get('geometry_type')}")
    total = int(info["features"] or 0)
    if total == 0:
        raise BuildError(f"{source.name} is empty")
    log(f"Reading {source.name}: {total:,} features" + (f" (only those in {area.slug})" if area else ""))

    fid_column = info.get("fid_column") or "fid"
    omit = set(spec.get("omit", ()))
    seen: set[str] = set()
    counts = {"read": 0, "written": 0, "repaired": 0, "skipped": 0}
    parents = ParentLookup() if spec.get("parents") else None
    mask = None
    if area is not None:
        source_crs = pyogrio.read_info(source, layer=spec["source_layer"])["crs"]
        mask = gpd.GeoSeries([area.geometry], crs="EPSG:4326").to_crs(source_crs).iloc[0]

    def batches():
        for offset in range(0, total, CHUNK_SIZE):
            frame = pyogrio.read_dataframe(
                source, layer=spec["source_layer"], columns=list(spec["fields"]),
                where=f'"{fid_column}" > {offset} AND "{fid_column}" <= {offset + CHUNK_SIZE}',
                mask=mask, use_arrow=True,
            )
            counts["read"] += len(frame)
            if frame.empty:
                continue
            if frame.crs is not None and frame.crs.to_epsg() != 4326:
                frame = frame.to_crs("EPSG:4326")
            geometries = list(frame.geometry.array)
            validity = shapely.is_valid(geometries)
            rows, kept, ids = [], [], []
            for values, geometry, valid in zip(
                frame[list(spec["fields"])].itertuples(index=False, name=None), geometries, validity
            ):
                props = {k: json_value(v) for k, v in zip(spec["fields"], values)}
                key_values = [props[k] for k in spec["key_fields"]]
                if any(v is None for v in key_values):
                    raise BuildError(f"{source.name} has a null ID in {spec['key_fields']}")
                key = "|".join(key_value(v) for v in key_values)
                if key in seen:
                    raise BuildError(f"{source.name} has a duplicate ID: {key}")
                seen.add(key)
                if geometry is not None and not valid:
                    geometry = shapely.make_valid(geometry)
                    counts["repaired"] += 1
                geometry = polygonal(geometry)
                if geometry is None:
                    counts["skipped"] += 1
                    continue
                rows.append({out_name(spec, k): v for k, v in props.items() if k not in omit})
                kept.append(geometry)
                ids.append(key)
            if not kept:
                continue
            counts["written"] += len(kept)
            result = gpd.GeoDataFrame(rows, geometry=kept, crs="EPSG:4326")
            if parents is not None:
                result = result.join(pd.DataFrame(parents.lookup(kept), index=result.index))
            if spec.get("bbox"):
                for name, column in zip(BBOX_FIELDS, shapely.bounds(kept).T):
                    result[name] = [round(float(v), 5) for v in column]
            result["tp_id"] = ids
            yield from pa.table(result.to_arrow(geometry_encoding="WKB")).to_batches()
            log(f"  {spec['id']}: {min(offset + CHUNK_SIZE, total):,}/{total:,}")

    stream = batches()
    first = next(stream, None)
    if first is None:
        raise BuildError(f"{source.name} produced no polygon features" + (f" in {area.slug}" if area else ""))
    reader = pa.RecordBatchReader.from_batches(first.schema, itertools.chain([first], stream))
    log(f"Writing {spec['id']} tiles (zoom {spec['min_zoom']}-{spec['max_zoom']}); this can take a long time")
    try:
        write_arrow(
            reader, str(output), layer=spec["id"], driver="PMTiles",
            geometry_type="MultiPolygon", geometry_name="geometry", crs="EPSG:4326",
            MINZOOM=spec["min_zoom"], MAXZOOM=spec["max_zoom"], **WRITE_OPTIONS,
        )
    except Exception as exc:
        raise BuildError(f"Could not write {spec['id']} tiles: {exc}") from exc
    if area is None and counts["read"] != total:
        raise BuildError(f"{source.name}: read {counts['read']:,} of {total:,} features")
    if counts["repaired"]:
        log(f"  Repaired {counts['repaired']:,} invalid geometries in the generated copy")
    if counts["skipped"]:
        log(f"  Skipped {counts['skipped']:,} features without polygon geometry")
    return {
        "feature_count": counts["written"],
        "source_feature_count": counts["read"] if area else total,
        "repaired_features": counts["repaired"],
        "skipped_non_polygon_features": counts["skipped"],
        "fields": output_fields(spec),
        "key_fields": [out_name(spec, f) for f in spec["key_fields"]],
        "min_zoom": spec["min_zoom"],
        "max_zoom": spec["max_zoom"],
    }


def layer_tiles(path: Path):
    with path.open("rb") as handle:
        get_bytes = MmapSource(handle)
        header = deserialize_header(get_bytes(0, 127))
        if not header["clustered"] or header["tile_compression"] != Compression.GZIP:
            raise BuildError(f"Unexpected PMTiles layout in {path.name}")
        for zxy, data in all_tiles(get_bytes):
            yield zxy_to_tileid(*zxy), zxy, data


def layer_fields(path: Path, layer_id: str) -> dict:
    """Typed field list GDAL wrote for a single-layer archive (GDAL readers build their schema from it)."""
    with path.open("rb") as handle:
        get_bytes = MmapSource(handle)
        header = deserialize_header(get_bytes(0, 127))
        metadata = json.loads(gzip.decompress(get_bytes(header["metadata_offset"], header["metadata_length"])))
    return next((l.get("fields", {}) for l in metadata.get("vector_layers", []) if l.get("id") == layer_id), {})


def merge_archives(paths: list[Path], output: Path, layers: tuple) -> None:
    fields = {s["id"]: layer_fields(p, s["id"]) for p, s in zip(paths, layers)}
    # Concatenated MVT messages with distinct layer names form one valid tile.
    merged = heapq.merge(*(layer_tiles(p) for p in paths), key=lambda item: item[0])
    count = 0
    with output.open("wb") as handle:
        writer = Writer(handle)
        for tile_id, group in itertools.groupby(merged, key=lambda item: item[0]):
            data = b"".join(gzip.decompress(item[2]) for item in group)
            writer.write_tile(tile_id, gzip.compress(data, mtime=0))
            count += 1
        if count == 0:
            raise BuildError("The combined archive contains no tiles")
        writer.finalize(
            {
                "tile_type": TileType.MVT, "tile_compression": Compression.GZIP,
                "min_lon_e7": 680000000, "min_lat_e7": 60000000,
                "max_lon_e7": 977000000, "max_lat_e7": 375000000,
                "center_zoom": 4, "center_lon_e7": 790000000, "center_lat_e7": 225000000,
            },
            {
                "name": "TerraPulse India administrative boundaries", "format": "pbf",
                "vector_layers": [
                    {"id": s["id"], "minzoom": s["min_zoom"], "maxzoom": s["max_zoom"], "fields": fields[s["id"]]}
                    for s in layers
                ],
            },
        )
    log(f"Merged {count:,} tiles")


def verify_archive(path: Path, layers: tuple) -> None:
    try:
        with path.open("rb") as handle:
            get_bytes = MmapSource(handle)
            header = deserialize_header(get_bytes(0, 127))
            metadata = json.loads(gzip.decompress(get_bytes(header["metadata_offset"], header["metadata_length"])))
            first = next(iter(all_tiles(get_bytes)), None)
    except Exception as exc:
        raise BuildError(f"Could not verify {path.name}: {exc}") from exc
    found = {layer["id"] for layer in metadata.get("vector_layers", [])}
    if first is None or found != {s["id"] for s in layers}:
        raise BuildError(f"{path.name} failed verification (layers {sorted(found)})")
    if header["min_zoom"] > min(s["min_zoom"] for s in layers) or header["max_zoom"] < max(s["max_zoom"] for s in layers):
        raise BuildError(f"{path.name} does not cover the expected zoom range")


def atomic_json(path: Path, value: dict, indent: int | None = 2) -> None:
    partial = path.with_name(path.name + ".partial")
    separators = None if indent else (",", ":")
    partial.write_text(json.dumps(value, indent=indent, separators=separators, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(partial, path)


def prune(paths: Paths, active: str) -> None:
    """Delete all but the newest archives and per-layer caches. Only runs with --prune."""
    versions = sorted(paths.tiles.glob("india-admin-*.pmtiles"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in versions[KEEP_VERSIONS:]:
        if old.stem != active:
            old.unlink(missing_ok=True)
            (paths.tiles / f"{old.stem}.parents.json").unlink(missing_ok=True)
            (paths.manifests / f"{old.stem}.json").unlink(missing_ok=True)
    for spec in LAYERS:
        cached = sorted(paths.cache.glob(f"{spec['id']}-*.pmtiles"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in cached[1:]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)


def cached_layer(paths: Paths, spec: dict) -> tuple[Path, str] | None:
    """Newest cached tiles for a layer, whatever source version produced them."""
    candidates = [
        p for p in paths.cache.glob(f"{spec['id']}-*.pmtiles")
        if p.with_suffix(".json").is_file()
    ]
    if not candidates:
        return None
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    return newest, newest.stem[len(spec["id"]) + 1:]


def build(selected: tuple, force: bool, area: Area | None = None, do_prune: bool = False) -> Paths:
    paths = test_paths(area) if area else production_paths()
    if area and do_prune:
        raise BuildError("--prune is only for production builds")
    for directory in (paths.boundary_dir, paths.tiles, paths.manifests, paths.cache):
        directory.mkdir(parents=True, exist_ok=True)

    plan = []
    selected_ids = {s["id"] for s in selected}
    parent_checksum = None
    for spec in LAYERS:
        if spec["id"] in selected_ids:
            source = SOURCE_DIR / spec["file"]
            if not source.is_file():
                raise BuildError(f"Missing source file: {source}")
            log(f"Hashing {spec['file']}")
            checksum = file_sha256(source)
            if spec.get("parents") and parent_checksum is None:
                parent_source = SOURCE_DIR / PARENT_SOURCE[0]
                if not parent_source.is_file():
                    raise BuildError(f"Missing parent source file: {parent_source}")
                log(f"Hashing {PARENT_SOURCE[0]} (village parents)")
                parent_checksum = file_sha256(parent_source)
            key = layer_key(spec, checksum, parent_checksum if spec.get("parents") else None, area)
            plan.append((spec, key, checksum, True))
        else:
            existing = cached_layer(paths, spec)
            if existing is None:
                log(f"Skipping {spec['id']}: not selected and no cached tiles yet")
                continue
            log(f"Keeping existing {spec['id']} tiles (not selected)")
            plan.append((spec, existing[1], None, False))
    if not plan:
        raise BuildError("No layers to build")
    layers = tuple(item[0] for item in plan)
    version = "india-admin-" + hashlib.sha256("|".join(f"{s['id']}:{k}" for s, k, _, _ in plan).encode()).hexdigest()[:16]
    with_parents = any(s.get("parents") for s in layers)

    archive = paths.tiles / f"{version}.pmtiles"
    names_file = paths.tiles / f"{version}.parents.json"
    saved = paths.manifests / f"{version}.json"
    if archive.is_file() and saved.is_file() and (names_file.is_file() or not with_parents) and not force:
        verify_archive(archive, layers)
        atomic_json(paths.active_manifest, json.loads(saved.read_text(encoding="utf-8")))
        log(f"Tiles are already up to date ({version}); nothing to rebuild")
        return paths

    layer_files, layer_meta, sources = [], [], []
    for spec, key, checksum, is_selected in plan:
        cached = paths.cache / f"{spec['id']}-{key}.pmtiles"
        meta_file = cached.with_suffix(".json")
        if cached.is_file() and meta_file.is_file() and not (force and is_selected):
            if is_selected:
                log(f"Reusing cached {spec['id']} tiles (source unchanged)")
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        else:
            staged = cached.with_name(cached.name + ".partial")
            for leftover in paths.cache.glob(staged.name + "*"):
                leftover.unlink(missing_ok=True)
            meta = write_layer_tiles(spec, staged, area)
            meta["source_sha256"] = checksum
            if spec.get("parents"):
                meta["parent_source_sha256"] = parent_checksum
            os.replace(staged, cached)
            atomic_json(meta_file, meta)
        layer_files.append(cached)
        sources.append({"file": spec["file"], "sha256": meta.get("source_sha256")})
        layer_meta.append({"id": spec["id"], **{k: v for k, v in meta.items() if not k.endswith("source_sha256")}})

    with tempfile.TemporaryDirectory(prefix="merge-", dir=paths.boundary_dir) as temp:
        staged_archive = Path(temp) / archive.name
        log("Combining layers")
        merge_archives(layer_files, staged_archive, layers)
        verify_archive(staged_archive, layers)
        shutil.move(str(staged_archive), archive)
    if with_parents:
        log("Writing sub-district names for village popups")
        atomic_json(names_file, parent_names(), indent=None)

    manifest = {
        "version": version,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "generator_version": GENERATOR_VERSION,
        "archive": archive.name,
        **({"parent_names": names_file.name} if with_parents else {}),
        **({"test_area": area.slug} if area else {}),
        "sources": sources,
        "layers": layer_meta,
    }
    atomic_json(saved, manifest)
    atomic_json(paths.active_manifest, manifest)
    if do_prune:
        prune(paths, version)
    if area:
        log(f"Test build written to {paths.boundary_dir}; the app's active manifest was not changed.")
    else:
        log(f"Published {archive} ({archive.stat().st_size:,} bytes). Hard-refresh the app to use it.")
    return paths


def resolve_layers(names: list[str]) -> tuple:
    if any(name.lower() == "all" for name in names):
        return LAYERS
    chosen = []
    for name in names:
        token = name.lower().removesuffix(".gpkg").removeprefix("india_").replace("_", "")
        match = next(
            (s for s in LAYERS if token in (s["id"], s["file"].lower().removesuffix(".gpkg").removeprefix("india_").replace("_", ""))),
            None,
        )
        if match is None:
            raise BuildError(f"Unknown layer '{name}'. Choose from: {', '.join(s['id'] for s in LAYERS)}, all")
        if match not in chosen:
            chosen.append(match)
    return tuple(chosen)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "area"


def resolve_area(state: str | None, bbox: str | None) -> Area | None:
    if state and bbox:
        raise BuildError("Use --state or --bbox, not both")
    if bbox:
        try:
            minx, miny, maxx, maxy = (float(v) for v in bbox.split(","))
        except ValueError:
            raise BuildError("--bbox must be min_lon,min_lat,max_lon,max_lat") from None
        if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90):
            raise BuildError("--bbox must be min_lon,min_lat,max_lon,max_lat with min < max")
        return Area(slugify(f"bbox {bbox}"), shapely.box(minx, miny, maxx, maxy))
    if state:
        frame = pyogrio.read_dataframe(SOURCE_DIR / "INDIA_STATES.gpkg", layer="INDIA_STATES",
                                       columns=["state_name"])
        match = frame[frame["state_name"].str.casefold() == state.casefold()]
        if match.empty:
            raise BuildError(f"Unknown state '{state}'. Choose from: {', '.join(sorted(frame['state_name'].dropna()))}")
        if match.crs is not None and match.crs.to_epsg() != 4326:
            match = match.to_crs("EPSG:4326")
        return Area(slugify(f"state {state}"), shapely.make_valid(shapely.union_all(list(match.geometry.array))))
    return None


def main() -> int:
    ids = ", ".join(s["id"] for s in LAYERS)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("layers", nargs="*", metavar="LAYER",
                        help=f"layers to update ({ids}) or 'all'; INDIA_*.gpkg file names also work")
    parser.add_argument("--force", action="store_true", help="rebuild the selected layers even if sources are unchanged")
    parser.add_argument("--state", help="test build: only features in this state (name as in INDIA_STATES.gpkg)")
    parser.add_argument("--bbox", help="test build: only features in min_lon,min_lat,max_lon,max_lat")
    parser.add_argument("--prune", action="store_true",
                        help=f"after a production build, delete all but the {KEEP_VERSIONS} newest archives and older layer caches")
    args = parser.parse_args()
    if not args.layers:
        parser.print_usage()
        log(f"Name the layers to update ({ids}) or use 'all'.")
        return 2
    try:
        build(resolve_layers(args.layers), args.force, resolve_area(args.state, args.bbox), args.prune)
    except (BuildError, OSError) as exc:
        log(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
