"""Hybrid DEM cache: generated per block of 1 km cells, stored per 1 km cell, reused by every analysis.

Why blocks: the delta correction needs kilometres of context (a reservoir can be wider than a 1 km cell, and
a cell inside one has no GEM-15 / Copernicus overlap of its own). So a block of block_cells x block_cells
national-grid cells is fused in one pass with a context ring of FusionParameters.context_m read around it.
Every cell of the block is then cut out and stored on its own, on the GEM-15 item's native 15 m UTM grid,
exactly like TerrainCellStore's GEM-15 windows, so the rest of TerraPulse reads hybrid cells the same way.

Layout (all under <data_dir>/store/dem/hybrid/<version_key>/<grid version>/<GEM-15 item key>/<block id>/):
    cells/<cell id>/halo-<n>/dem.tif       float32 hybrid elevation (NaN = NoData), EGM96
    cells/<cell id>/halo-<n>/source.tif    uint8 source code: 0 NoData, 1 GEM-15, 2 Copernicus, 3 interpolated
    copernicus_glo30.tif, elevation_delta.tif, source_mask.tif   block QA rasters (COG), block extent only
    metadata.json                          provenance, parameters, source shares and review flags
    complete-halo-<n>                      written last: every cell of the block exists for that halo
The version key hashes the processing version and every parameter, so changing any of them makes a new
cache next to the old one instead of mixing results.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time

from . import _projenv
_projenv.sanitize()

import numpy as np
import rasterio
import rasterio.shutil
from affine import Affine
from pyproj import Transformer
from rasterio.errors import RasterioError
from rasterio.io import MemoryFile
from rasterio.transform import array_bounds
from rasterio.windows import Window

from .dem_hybrid import (
    SOURCE_COPERNICUS, SOURCE_GEM15, SOURCE_INTERPOLATED, SOURCE_NODATA, FusionParameters, fuse,
)
from .dem_sources import (
    COPERNICUS_COLLECTION, COPERNICUS_DATASET, COPERNICUS_STAC_API, COPERNICUS_VERTICAL_DATUM,
    CopernicusCatalog, read_copernicus_on_grid,
)
from .terrain_source import (
    GEM15_DATASET, GEM15_VERSION, GEM15_VERTICAL_DATUM, Gem15Item, TerrainCellStore, TerrainSourceError,
    TerrainWindow, _asset_path, _validate_dataset, window_for_cell,
)

HYBRID_DATASET = "TerraPulse Hybrid DEM"
HYBRID_PROCESSING_VERSION = "hybrid-dem-v1"
LOCK_STALE_SECONDS = 15 * 60
LOCK_TIMEOUT_SECONDS = 30 * 60


@dataclass(frozen=True)
class DemSettings:
    source: str = "hybrid"                 # "hybrid" or "gem15" (GEM-15 only, the earlier behaviour)
    block_cells: int = 10                  # generation block side, in 1 km cells
    copernicus_stac_api: str = COPERNICUS_STAC_API
    params: FusionParameters = field(default_factory=FusionParameters)

    def __post_init__(self):
        if self.source not in ("hybrid", "gem15"):
            raise ValueError("dem.source must be 'hybrid' or 'gem15'")
        if not isinstance(self.block_cells, int) or not 1 <= self.block_cells <= 50:
            raise ValueError("dem.block_cells must be an integer from 1 to 50")

    @classmethod
    def from_settings(cls, settings) -> "DemSettings":
        raw = dict(getattr(settings, "raw", {}).get("dem") or {})
        known = FusionParameters.__dataclass_fields__
        params = FusionParameters(**{k: float(raw.pop(k)) for k in list(raw) if k in known})
        return cls(params=params, **raw)

    @property
    def version_key(self) -> str:
        identity = {"processing_version": HYBRID_PROCESSING_VERSION, "gem15": f"{GEM15_DATASET} {GEM15_VERSION}",
                    "secondary": COPERNICUS_COLLECTION, "block_cells": self.block_cells,
                    "params": self.params.as_dict()}
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:12]

    @property
    def label(self) -> str:
        """The DEM identity every derived product records (and that terrain signatures include)."""
        if self.source == "gem15":
            return f"{GEM15_DATASET}-{GEM15_VERSION}"
        return f"{HYBRID_PROCESSING_VERSION}-{self.version_key}"


def make_terrain_store(data_dir, grid, dem: DemSettings | None = None):
    dem = dem or DemSettings()
    return TerrainCellStore(data_dir, grid) if dem.source == "gem15" else HybridCellStore(data_dir, grid, dem)


@contextmanager
def _file_lock(path: Path):
    """Cross-process exclusive lock (the API and the worker are separate processes)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(handle, str(os.getpid()).encode())
            os.close(handle)
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > LOCK_STALE_SECONDS:
                    path.unlink(missing_ok=True)   # left by a process that died mid-generation
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() - start > LOCK_TIMEOUT_SECONDS:
                raise TerrainSourceError(f"Timed out waiting for hybrid DEM block lock {path.parent.name}")
            time.sleep(0.25)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def _write_raster(path: Path, values: np.ndarray, crs, transform, nodata, tags: dict, cog: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    profile = dict(driver="GTiff", width=values.shape[1], height=values.shape[0], count=1,
                   dtype=str(values.dtype), crs=crs, transform=transform, nodata=nodata, compress="DEFLATE")
    handle, stage = tempfile.mkstemp(prefix=path.stem + "-", suffix=".tif", dir=path.parent)
    os.close(handle)
    try:
        if cog:
            with MemoryFile() as memory:
                with memory.open(**profile) as dataset:
                    dataset.write(values, 1)
                    dataset.update_tags(**tags)
                with memory.open() as dataset:
                    rasterio.shutil.copy(dataset, stage, driver="COG", compress="DEFLATE")
        else:
            with rasterio.open(stage, "w", **profile) as dataset:
                dataset.write(values, 1)
                dataset.update_tags(**tags)
        os.replace(stage, path)
    finally:
        if os.path.exists(stage):
            os.unlink(stage)


class HybridCellStore:
    """Drop-in for TerrainCellStore: read_cell returns a hybrid DEM window (with its source codes)."""

    def __init__(self, root, grid, dem: DemSettings | None = None, copernicus: CopernicusCatalog | None = None):
        self.dem = dem or DemSettings()
        self.grid = grid
        self.root = Path(root) / "store" / "dem" / "hybrid" / self.dem.version_key / grid.version
        self.copernicus = copernicus or CopernicusCatalog(self.dem.copernicus_stac_api)
        self._thread_locks: dict[Path, threading.Lock] = {}
        self._guard = threading.Lock()

    # ---- addressing -------------------------------------------------------------------------------------
    def block_id(self, cell_id: str) -> str:
        _, x_text, y_text = cell_id.rsplit("_", 2)
        size = self.dem.block_cells
        return f"b{math.floor(int(x_text) / size)}_{math.floor(int(y_text) / size)}"

    def block_cells(self, block_id: str) -> list[str]:
        bx, by = (int(v) for v in block_id[1:].split("_"))
        size = self.dem.block_cells
        return [self.grid.cell_id(bx * size + dx, by * size + dy) for dy in range(size) for dx in range(size)]

    def block_dir(self, item: Gem15Item, block_id: str) -> Path:
        return self.root / item.cache_key / block_id

    def cell_dir(self, item: Gem15Item, cell_id: str, halo_pixels: int = 2) -> Path:
        return self.block_dir(item, self.block_id(cell_id)) / "cells" / cell_id / f"halo-{halo_pixels}"

    def block_metadata(self, item: Gem15Item, block_id: str) -> dict | None:
        path = self.block_dir(item, block_id) / "metadata.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    # ---- reading ----------------------------------------------------------------------------------------
    def read_cell(self, item: Gem15Item, cell_id: str, halo_pixels: int = 2) -> TerrainWindow:
        if halo_pixels < 0:
            raise ValueError("halo_pixels must be non-negative")
        window = window_for_cell(item, self.grid, cell_id, halo_pixels)
        directory = self.cell_dir(item, cell_id, halo_pixels)
        cache_hit = (directory / "dem.tif").exists() and (directory / "source.tif").exists()
        if not cache_hit:
            self._ensure_block(item, self.block_id(cell_id), halo_pixels)
            if not (directory / "dem.tif").exists():
                raise TerrainSourceError(f"Hybrid DEM block did not produce cell {cell_id}")
        return self._read_cached(item, cell_id, directory, window, halo_pixels, cache_hit)

    def _read_cached(self, item, cell_id, directory, expected: Window, halo_pixels, cache_hit) -> TerrainWindow:
        expected_transform = item.transform @ Affine.translation(expected.col_off, expected.row_off)
        try:
            with rasterio.open(directory / "dem.tif") as dem, rasterio.open(directory / "source.tif") as source:
                tags = dem.tags()
                if (tags.get("version_key") != self.dem.version_key or tags.get("source_key") != item.cache_key
                        or tags.get("cell_id") != cell_id or tags.get("halo_pixels") != str(halo_pixels)
                        or dem.crs != item.crs or dem.width != int(expected.width)
                        or dem.height != int(expected.height) or source.shape != dem.shape
                        or not np.allclose(tuple(dem.transform)[:6], tuple(expected_transform)[:6], rtol=0, atol=1e-6)):
                    raise TerrainSourceError(f"Cached hybrid DEM cell is incompatible for {cell_id}")
                values = dem.read(1, masked=True)
                codes = source.read(1)
                return TerrainWindow(cell_id, item.item_id, values, item.crs, dem.transform, cache_hit, codes)
        except RasterioError as exc:
            raise TerrainSourceError(f"Cached hybrid DEM cell is corrupt for {cell_id}") from exc

    # ---- generation -------------------------------------------------------------------------------------
    def _ensure_block(self, item: Gem15Item, block_id: str, halo_pixels: int) -> None:
        block_dir = self.block_dir(item, block_id)
        marker = block_dir / f"complete-halo-{halo_pixels}"
        with self._guard:
            thread_lock = self._thread_locks.setdefault(block_dir, threading.Lock())
        with thread_lock, _file_lock(block_dir / ".lock"):
            if not marker.exists():        # another thread or process may have finished it while we waited
                self._generate_block(item, block_id, halo_pixels)
                marker.write_text(dt.datetime.now(dt.timezone.utc).isoformat(), encoding="utf-8")

    def _generate_block(self, item: Gem15Item, block_id: str, halo_pixels: int) -> None:
        params = self.dem.params
        cell_windows = {}
        for cell_id in self.block_cells(block_id):
            try:
                cell_windows[cell_id] = window_for_cell(item, self.grid, cell_id, halo_pixels)
            except TerrainSourceError:
                continue        # this cell lies outside the GEM-15 item
        if not cell_windows:
            raise TerrainSourceError(f"GEM-15 item {item.item_id} does not cover hybrid DEM block {block_id}")
        core_col0 = min(int(w.col_off) for w in cell_windows.values())
        core_row0 = min(int(w.row_off) for w in cell_windows.values())
        core_col1 = max(int(w.col_off + w.width) for w in cell_windows.values())
        core_row1 = max(int(w.row_off + w.height) for w in cell_windows.values())
        context_px = math.ceil(params.context_m / item.resolution)
        col0, row0 = max(0, core_col0 - context_px), max(0, core_row0 - context_px)
        col1, row1 = min(item.width, core_col1 + context_px), min(item.height, core_row1 + context_px)
        window = Window(col0, row0, col1 - col0, row1 - row0)

        for attempt in range(3):
            try:
                with rasterio.open(_asset_path(item.asset_href)) as source:
                    _validate_dataset(source, item)
                    gem = source.read(1, window=window, masked=True).filled(np.nan).astype(np.float32)
                    transform = source.window_transform(window)
                break
            except RasterioError as exc:
                if attempt == 2:
                    raise TerrainSourceError(
                        f"Could not read GEM-15 DTM for hybrid block {block_id} from item {item.item_id}: {exc}") from exc
                time.sleep(0.5 * (2 ** attempt))

        geographic = Transformer.from_crs(item.crs, 4326, always_xy=True).transform_bounds(
            transform.c, transform.f + transform.e * gem.shape[0],
            transform.c + transform.a * gem.shape[1], transform.f, densify_pts=21)
        cop_items = self.copernicus.items_for_bounds(geographic) if np.isnan(gem).any() else []
        cop = (read_copernicus_on_grid(cop_items, item.crs, transform, gem.shape) if cop_items
               else np.full(gem.shape, np.nan, dtype=np.float32))

        core = np.zeros(gem.shape, dtype=bool)
        core[core_row0 - row0:core_row1 - row0, core_col0 - col0:core_col1 - col0] = True
        result = fuse(gem, cop, item.resolution, params, stats_mask=core)

        block_dir = self.block_dir(item, block_id)
        tags = {"dataset": HYBRID_DATASET, "processing_version": HYBRID_PROCESSING_VERSION,
                "version_key": self.dem.version_key, "source_key": item.cache_key, "source_item_id": item.item_id,
                "block_id": block_id, "vertical_datum": GEM15_VERTICAL_DATUM, "units": "m"}
        for cell_id, cell_window in cell_windows.items():
            r0, c0 = int(cell_window.row_off) - row0, int(cell_window.col_off) - col0
            r1, c1 = r0 + int(cell_window.height), c0 + int(cell_window.width)
            cell_transform = item.transform @ Affine.translation(cell_window.col_off, cell_window.row_off)
            directory = self.cell_dir(item, cell_id, halo_pixels)
            cell_tags = tags | {"cell_id": cell_id, "halo_pixels": str(halo_pixels)}
            _write_raster(directory / "source.tif", result.source[r0:r1, c0:c1], item.crs, cell_transform,
                          SOURCE_NODATA, cell_tags)
            _write_raster(directory / "dem.tif", result.dem[r0:r1, c0:c1], item.crs, cell_transform,
                          np.nan, cell_tags)

        core_slice = (slice(core_row0 - row0, core_row1 - row0), slice(core_col0 - col0, core_col1 - col0))
        core_transform = item.transform @ Affine.translation(core_col0, core_row0)
        if not (block_dir / "metadata.json").exists():
            for name, values, nodata in (("copernicus_glo30.tif", cop, np.nan),
                                         ("elevation_delta.tif", result.delta, np.nan),
                                         ("source_mask.tif", result.source, SOURCE_NODATA)):
                _write_raster(block_dir / name, values[core_slice], item.crs, core_transform, nodata, tags, cog=True)
            core_bounds = array_bounds(core_row1 - core_row0, core_col1 - core_col0, core_transform)
            metadata = {
                "grid_id": block_id,
                "dataset_name": HYBRID_DATASET,
                "primary_source": f"{GEM15_DATASET} {GEM15_VERSION} DTM",
                "secondary_source": COPERNICUS_DATASET,
                "processing_version": HYBRID_PROCESSING_VERSION,
                "version_key": self.dem.version_key,
                "generation_date": dt.datetime.now(dt.timezone.utc).isoformat(),
                "crs": item.crs.to_string(),
                "resolution": item.resolution,
                "extent": list(core_bounds),
                "extent_lonlat": list(Transformer.from_crs(item.crs, 4326, always_xy=True).transform_bounds(
                    *core_bounds, densify_pts=21)),
                "width": core_col1 - core_col0,
                "height": core_row1 - core_row0,
                "context_m": params.context_m,
                "nodata_percentage": result.stats["nodata_pct"],
                "gem15_percentage": result.stats["gem15_pct"],
                "copernicus_percentage": result.stats["copernicus_pct"],
                "interpolation_percentage": result.stats["interpolation_pct"],
                "sea_percentage": result.stats["sea_pct"],
                "source_versions": {
                    "gem15": {"item_id": item.item_id, "updated": item.updated, "asset": item.asset_href},
                    "copernicus": [{"item_id": c.item_id, "updated": c.updated, "asset": c.href} for c in cop_items],
                },
                "vertical_datum": GEM15_VERTICAL_DATUM,
                "secondary_vertical_datum": COPERNICUS_VERTICAL_DATUM,
                "vertical_datum_note": "Copernicus is not converted; the delta correction maps it onto GEM-15 heights.",
                "parameters": params.as_dict(),
                "quality": {k: result.stats[k] for k in (
                    "gem15_gap_pct", "overlap_pixels", "overlap_delta_m", "applied_delta_abs_p95_m",
                    "boundary_step_median_m")},
                "flags": result.stats["flags"],
                "cells": sorted(cell_windows),
            }
            (block_dir / "metadata.json").write_text(json.dumps(metadata, indent=1), encoding="utf-8")


def source_composition(source: np.ndarray, mask: np.ndarray) -> dict:
    total = int(mask.sum()) or 1
    share = lambda code: 100 * float(((source == code) & mask).sum()) / total
    return {"gem15_pct": share(SOURCE_GEM15), "copernicus_pct": share(SOURCE_COPERNICUS),
            "interpolation_pct": share(SOURCE_INTERPOLATED), "nodata_pct": share(SOURCE_NODATA)}


def get_dem(geometry, national_grid, data_dir, dem: DemSettings | None = None, progress=lambda *_args: None) -> dict:
    """The one DEM entry point for analyses: elevation for a WGS84 AOI (with hydrology context), from the cache,
    generating any missing blocks. Returns elevation/valid/source arrays on the AOI's 15 m UTM grid plus metadata."""
    from .terrain import assemble_dtm, fetch_terrain_windows

    dem = dem or DemSettings()
    store = make_terrain_store(data_dir, national_grid, dem)
    grid, windows, items = fetch_terrain_windows(geometry, national_grid, data_dir, progress, store=store)
    elevation, valid, source = assemble_dtm(windows, grid, with_source=True)
    metadata = {
        "dem_source": dem.source,
        "dem_version": dem.label,
        "vertical_datum": GEM15_VERTICAL_DATUM,
        "crs": grid.crs.to_string(),
        "resolution_m": 15,
    }
    if isinstance(store, HybridCellStore) and source is not None:
        by_id = {item.item_id: item for item in items}
        blocks = {(w.source_item_id, store.block_id(w.cell_id)) for w in windows}
        records = [m for item_id, block in sorted(blocks)
                   if (m := store.block_metadata(by_id[item_id], block)) is not None]
        metadata |= {
            "dataset": HYBRID_DATASET,
            "processing_version": HYBRID_PROCESSING_VERSION,
            "version_key": dem.version_key,
            "primary_source": f"{GEM15_DATASET} {GEM15_VERSION} DTM",
            "secondary_source": COPERNICUS_DATASET,
            "secondary_vertical_datum": COPERNICUS_VERTICAL_DATUM,
            "composition": source_composition(source, grid.aoi_mask),
            "parameters": dem.params.as_dict(),
            "blocks": [{"grid_id": m["grid_id"], "gem15_item": m["source_versions"]["gem15"]["item_id"],
                        "generation_date": m["generation_date"], "flags": m["flags"]} for m in records],
            "copernicus_items": sorted({c["item_id"] for m in records for c in m["source_versions"]["copernicus"]}),
            "flags": sorted({flag for m in records for flag in m["flags"]}),
        }
    else:
        metadata |= {"dataset": GEM15_DATASET, "composition": None}
    return {"grid": grid, "elevation": elevation, "valid": valid, "source": source, "items": items,
            "metadata": metadata}


def dem_coverage(geometry, national_grid, data_dir, dem: DemSettings | None = None) -> dict:
    """Which hybrid DEM blocks a WGS84 AOI needs and which are already cached (no network access)."""
    dem = dem or DemSettings()
    base = {"dem_source": dem.source, "dem_version": dem.label}
    if dem.source == "gem15":
        return base | {"blocks_total": 0, "blocks_cached": 0, "cached_pct": None, "blocks": []}
    store = HybridCellStore(data_dir, national_grid, dem)
    west, south, east, north = Transformer.from_crs(4326, national_grid.crs, always_xy=True).transform_bounds(
        *geometry.bounds, densify_pts=21)
    x0, y0 = national_grid.cell_indices(west, south)
    x1, y1 = national_grid.cell_indices(east, north)
    size = dem.block_cells
    blocks = sorted({f"b{math.floor(x / size)}_{math.floor(y / size)}"
                     for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)})
    records = []
    for block_id in blocks:
        done = sorted(store.root.glob(f"*/{block_id}/complete-halo-2"))
        metadata = [json.loads(m.read_text(encoding="utf-8"))
                    for m in (path.parent / "metadata.json" for path in done) if m.exists()]
        records.append({"grid_id": block_id, "cached": bool(done),
                        "flags": sorted({flag for m in metadata for flag in m["flags"]}),
                        "generation_date": max((m["generation_date"] for m in metadata), default=None)})
    cached = sum(record["cached"] for record in records)
    return base | {"processing_version": HYBRID_PROCESSING_VERSION, "parameters": dem.params.as_dict(),
                   "blocks_total": len(records), "blocks_cached": cached,
                   "cached_pct": 100 * cached / len(records) if records else None, "blocks": records}
