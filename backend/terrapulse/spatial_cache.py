"""On-demand, pixel-coverage-aware 1 km cell-month vegetation cache."""
from __future__ import annotations

import json
import math
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import zarr
from numcodecs import Blosc
from rasterio.features import geometry_mask
from shapely.geometry import box, mapping, shape

from .blocks import block_grid, block_settings, cell_slices, fetch_splitting, group_cells, run_parallel
from .dates import month_bounds, retry_no_imagery
from .grid import RegionGrid, build_cell_grid
from .products import VARS as VEGETATION_VARS
from .run_logging import timed_operation
from .water import COUNT_NODATA, SOURCE_PROCESSING_VERSION, WATER_COLLECTION, WATER_VARS


class SpatialCacheError(RuntimeError):
    pass


class CellGroup:
    """Read access to one cell-month Zarr (v2) group: its attributes, and its arrays by name.

    An area has tens of thousands of these small groups and opening one through the zarr library takes
    longer than fetching it, so the single-chunk layout write_cell produces is decoded directly.
    Any other layout is read with zarr."""

    def __init__(self, path):
        self.path = Path(path)
        self.attrs = json.loads((self.path / ".zattrs").read_text(encoding="utf-8"))

    def __getitem__(self, name):
        meta = json.loads((self.path / name / ".zarray").read_text(encoding="utf-8"))
        shape, codec = tuple(meta["shape"]), meta.get("compressor") or {}
        if (meta.get("zarr_format") != 2 or meta.get("chunks") != meta["shape"] or codec.get("id") != "blosc"
                or meta.get("filters") or meta.get("order") != "C"):
            return np.asarray(zarr.open_group(str(self.path), mode="r", zarr_format=2)[name][:])
        try:
            payload = (self.path / name / ".".join("0" for _ in shape)).read_bytes()
        except FileNotFoundError:          # Zarr leaves out a chunk that only holds the fill value
            return np.full(shape, meta["fill_value"], dtype=np.dtype(meta["dtype"]))
        return np.frombuffer(Blosc().decode(payload), dtype=np.dtype(meta["dtype"])).reshape(shape)


class CellRasterStore:
    """Sparse Zarr groups, with one 100 x 100 raster per requested cell and month."""

    def __init__(self, S, db, grid, discover_fn=None, product="vegetation"):
        self.S, self.db, self.grid = S, db, grid
        if product not in ("vegetation", "water"):
            raise ValueError(f"Unknown sparse cache product '{product}'")
        self.product = product
        if product == "water":
            self.product_hash = S.water_store_hash
            self.vars = WATER_VARS
            self.source_collection = WATER_COLLECTION
            self.source_processing_version = SOURCE_PROCESSING_VERSION
            self.valid_count_name = "valid_count"
            if discover_fn is None:
                from .gee import discover_dynamic_world
                discover_fn = lambda bbox, start, end: discover_dynamic_world(S, bbox, start, end)
            from .gee import read_month_dynamic_world
            self.read_month = lambda scenes, cell_grid, _classes, retries=0: read_month_dynamic_world(
                S, scenes, cell_grid, retries
            )
        else:
            self.product_hash = S.store_hash
            self.vars = VEGETATION_VARS
            self.source_collection = S.data_source.gee_collection
            self.source_processing_version = "gee_monthly_metrics_v1"
            self.valid_count_name = "n_valid"
            if discover_fn is None:
                from .gee import discover_gee
                discover_fn = lambda bbox, start, end: discover_gee(S, bbox, start, end)
            from .gee import read_month_gee
            self.read_month = lambda scenes, cell_grid, classes, retries=0: read_month_gee(
                S, scenes, cell_grid, classes, retries
            )
        self.root = S.data_dir / "store" / product / S.grid.version / self.product_hash
        self.discover = discover_fn
        self._write_lock = threading.Lock()
        self._request_cells = {}
        self.g = SimpleNamespace(attrs={"store_hash": self.product_hash, "crs": grid.crs,
            "grid_version": S.grid.version, "grid_origin_m": list(S.grid.origin_m),
            "cell_size_m": S.grid.cell_size_m, "pixel_size": S.grid.pixel_size,
            "storage": "sparse-cell-month", "product_hash": self.product_hash,
            "product": product, "source_collection": self.source_collection})

    def cell_path(self, cell_id, label):
        year, month = label.split("-")
        return self.root / cell_id / year / f"{month}.zarr"

    def _open_group_path(self, candidate):
        if not (candidate / ".zgroup").exists():
            return None
        try:
            group = CellGroup(candidate)
            if group.attrs.get("product_hash") == self.product_hash or self._compatible_gee_group(group):
                return group
        except (OSError, ValueError, zarr.errors.ZarrError):
            pass
        return None

    def _open_group(self, cell_id, label, storage_path=None):
        path = self.cell_path(cell_id, label)
        candidates = []
        if storage_path:
            candidates.append(Path(storage_path))
        if path not in candidates:
            candidates.append(path)
        if path.parent.exists():
            candidates.extend(sorted(path.parent.glob(path.name + ".old-*"), reverse=True))
        for candidate in candidates:
            group = self._open_group_path(candidate)
            if group is not None:
                return group
        # GEE project IDs select the billing/auth context and do not change
        # pixels. Search other product hashes only when the direct cache misses.
        if self.root.parent.exists():
            for root in self.root.parent.iterdir():
                if root == self.root or not (root / cell_id).is_dir():
                    continue
                candidate = root / cell_id / label[:4] / f"{label[5:]}.zarr"
                group = self._open_group_path(candidate)
                if group is not None:
                    return group
        return None

    def _is_stored(self, cell_id, label, storage_path):
        """Whether an indexed cell-month's files are where the index says (without opening them)."""
        return any((Path(path) / ".zgroup").is_file() for path in (storage_path, self.cell_path(cell_id, label)) if path)

    def _cells_with_files(self, cell_ids):
        """The cells that have any month on disk, under this or an earlier product version."""
        if not cell_ids or not self.root.parent.exists():
            return set()
        roots = [root for root in self.root.parent.iterdir() if root.is_dir()]
        return {cell_id for cell_id in cell_ids if any((root / cell_id).is_dir() for root in roots)}

    def _compatible_gee_group(self, group):
        attrs = group.attrs
        compatible = (
            attrs.get("product_hash") != self.product_hash
            and attrs.get("source_provider") == "gee"
            and attrs.get("source_collection") == self.source_collection
            and attrs.get("grid_version") == self.S.grid.version
            and attrs.get("processing_version") == self.source_processing_version
            and attrs.get("band_names") == list(self.vars)
        )
        if self.product == "vegetation":
            compatible = (
                compatible
                and attrs.get("valid_scl_classes") == list(self.S.data_source.valid_scl_classes)
                and float(attrs.get("high_ndvi_threshold", -1)) == float(self.S.ndvi.high_ndvi_threshold)
            )
        return compatible

    def _index_compatible_group(self, cell_id, label, group):
        attrs = group.attrs
        old_hash = attrs.get("product_hash")
        old_row = self.db.get_cell_product(self.S.grid.version, cell_id, label, old_hash) if old_hash else None
        if old_row:
            status = old_row["status"]
            storage_path = old_row["storage_path"]
            covered_pixels = old_row["covered_pixels"]
            valid_pixels = old_row["valid_pixels"]
            scene_ids = json.loads(old_row["scene_ids"] or "[]")
            warnings = json.loads(old_row["warnings"] or "[]")
            seconds = old_row["seconds"] or 0
        else:
            status = attrs.get("status", "valid")
            storage_path = str(group.path)
            covered_pixels = int(attrs.get("covered_pixels", 0))
            valid_pixels = int(attrs.get("valid_pixels", 0))
            scene_ids, warnings, seconds = [], [], 0
        self.db.put_cell_product(self.S.grid.version, cell_id, label, self.product_hash,
            status, storage_path, covered_pixels, valid_pixels, scene_ids, warnings, seconds,
            product=self.product)
        return {"status": status}

    def index_compatible_cache(self, geometry, labels):
        """Index reusable compatible Zarr groups before analysis deduplication."""
        indexed = 0; cells = self.request_cells(geometry)
        cell_ids = [self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells]
        rows = self.db.cell_product_versions(
            self.S.grid.version, cell_ids, labels[0], labels[-1], self.product_hash
        ) if labels else []
        present = {(row["cell_id"], row["month"]) for row in rows}
        stored = self._cells_with_files({cell_id for cell_id in cell_ids
                                         if any((cell_id, label) not in present for label in labels)})
        for label in labels:
            for cell_id in cell_ids:
                if cell_id not in stored or (cell_id, label) in present:
                    continue
                group = self._open_group(cell_id, label)
                if group is not None:
                    self._index_compatible_group(cell_id, label, group)
                    indexed += 1
        return indexed

    def read_cell(self, cell_id, label):
        group = self._open_group(cell_id, label)
        h = int(self.S.grid.cell_size_m / self.S.grid.pixel_size)
        if group is None:
            arrays = {k: np.full((h, h), fill, dtype=np.dtype(dtype)) for k, (dtype, fill) in self.vars.items()}
            return arrays, np.zeros((h, h), dtype=bool)
        return self._read_group(group)

    def _read_group(self, group):
        return {name: np.array(group[name]) for name in self.vars}, np.array(group["coverage"], dtype=bool)

    def write_cell(self, cell_id, label, arrays, coverage, metadata):
        path = self.cell_path(cell_id, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        stage = path.with_name(path.name + ".stage-" + uuid.uuid4().hex)
        comp = Blosc(cname="zstd", clevel=int(self.S.processing.compression_level), shuffle=Blosc.BITSHUFFLE)
        try:
            stage.mkdir()
            attrs = {"cell_id": cell_id, "grid_version": self.S.grid.version,
                "crs": self.S.grid.crs, "origin_m": list(self.S.grid.origin_m),
                "cell_size_m": self.S.grid.cell_size_m, "pixel_size": self.S.grid.pixel_size,
                "month": label, "product_hash": self.product_hash,
                "source_provider": "gee", "source_collection": self.source_collection,
                "processing_version": self.source_processing_version,
                "band_names": list(self.vars), "band_dtypes": {k: v[0] for k, v in self.vars.items()},
                "band_nodata": {k: v[1] for k, v in self.vars.items()},
                "product": self.product, **metadata}
            if self.product == "vegetation":
                attrs.update({
                    "ndvi_encoding_scale": 10000,
                    "valid_scl_classes": list(self.S.data_source.valid_scl_classes),
                    "high_ndvi_threshold": float(self.S.ndvi.high_ndvi_threshold),
                })
            # Zarr v2 files, written directly: the zarr library needs about 0.1 s for these five small arrays.
            (stage / ".zgroup").write_text('{"zarr_format": 2}', encoding="utf-8")
            (stage / ".zattrs").write_text(json.dumps(attrs), encoding="utf-8")
            for name, values in (*((name, arrays[name]) for name in self.vars), ("coverage", coverage.astype(np.uint8))):
                values = np.ascontiguousarray(values)
                folder = stage / name
                folder.mkdir()
                (folder / ".zarray").write_text(json.dumps({
                    "zarr_format": 2, "shape": list(values.shape), "chunks": list(values.shape),
                    "dtype": values.dtype.str, "fill_value": 0, "order": "C", "filters": None,
                    "dimension_separator": ".", "compressor": comp.get_config(),
                }), encoding="utf-8")
                if values.any():
                    (folder / "0.0").write_bytes(comp.encode(values))
            # The stage is a complete replacement group. Rename keeps readers from seeing a partial Zarr group.
            with self._write_lock:
                backup = path.with_name(path.name + ".old-" + uuid.uuid4().hex)
                if path.exists(): path.rename(backup)
                try: stage.rename(path)
                except BaseException:
                    if backup.exists() and not path.exists(): backup.rename(path)
                    raise
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def read_all(self, label, win=None):
        if win is None: raise SpatialCacheError("Sparse reads require an explicit raster window")
        r0, r1, c0, c1 = win
        out = {name: np.full((r1-r0, c1-c0), fill, dtype=np.dtype(dtype)) for name, (dtype, fill) in self.vars.items()}
        res, cell = self.grid.pixel_size, self.grid.cell_size_m
        ox, oy = self.grid.grid_origin
        xlo = self.grid.transform.c + c0 * self.grid.transform.a
        xhi = self.grid.transform.c + c1 * self.grid.transform.a
        yhi = self.grid.transform.f + r0 * self.grid.transform.e
        ylo = self.grid.transform.f + r1 * self.grid.transform.e
        ix0, ix1 = math.floor((xlo-ox)/cell), math.floor((xhi-ox-1e-7)/cell)
        iy0, iy1 = math.floor((ylo-oy)/cell), math.floor((yhi-oy-1e-7)/cell)
        cached = self.db.cached_cells_in_window(self.S.grid.version, self.product_hash, label, ix0, ix1, iy0, iy1)
        cols = np.arange(c0, c1); rows = np.arange(r0, r1)
        xc = self.grid.transform.c + self.grid.transform.a * (cols + .5)
        yc = self.grid.transform.f + self.grid.transform.e * (rows + .5)
        ix = np.floor((xc - ox) / cell).astype(int); iy = np.floor((yc - oy) / cell).astype(int)

        def place(item):                   # cells do not overlap, so threads never write the same pixels
            cx, cy = item["cell_x"], item["cell_y"]
            group = self._open_group(item["cell_id"], label)
            if group is None: return
            row_positions, col_positions = np.flatnonzero(iy == cy), np.flatnonzero(ix == cx)
            if not len(row_positions) or not len(col_positions): return
            local_cols = np.floor((xc[col_positions]-(ox+cx*cell))/res).astype(int)
            local_rows = np.floor(((oy+(cy+1)*cell)-yc[row_positions])/res).astype(int)
            for name in self.vars:
                out[name][np.ix_(row_positions, col_positions)] = group[name][np.ix_(local_rows, local_cols)]

        if len(cached) < 16:
            for item in cached: place(item)
        else:
            with ThreadPoolExecutor(max_workers=8) as pool: list(pool.map(place, cached))
        return out

    def request_cells(self, geometry):
        """Grid cells the AOI touches, as (ix, iy, cell grid, AOI mask). Every step of a run asks for them again."""
        key = json.dumps(geometry, sort_keys=True)
        if key not in self._request_cells:
            while len(self._request_cells) >= 4:
                self._request_cells.pop(next(iter(self._request_cells)), None)
            self._request_cells[key] = self._find_request_cells(geometry)
        return list(self._request_cells[key])

    def _find_request_cells(self, geometry):
        geom = shape(geometry); projected = self.grid.to_grid(geom)
        r0, r1, c0, c1 = self.grid.window_for_bounds(projected.bounds)
        cell = self.grid.cell_size_m
        ox, oy = self.grid.grid_origin
        xlo = self.grid.transform.c + c0*self.grid.transform.a
        xhi = self.grid.transform.c + c1*self.grid.transform.a
        yhi = self.grid.transform.f + r0*self.grid.transform.e
        ylo = self.grid.transform.f + r1*self.grid.transform.e
        ix0, ix1 = math.floor((xlo-ox)/cell), math.floor((xhi-ox-1e-7)/cell)
        iy0, iy1 = math.floor((ylo-oy)/cell), math.floor((yhi-oy-1e-7)/cell)
        cells = []
        for iy in range(iy0, iy1+1):
            for ix in range(ix0, ix1+1):
                cellgrid = build_cell_grid(self.S, ix, iy)
                x0, y0 = self.S.grid.origin_m[0] + ix*cell, self.S.grid.origin_m[1] + iy*cell
                cellbox = box(x0, y0, x0+cell, y0+cell)
                intersection = projected.intersection(cellbox)
                if intersection.is_empty: continue
                mask = geometry_mask([mapping(projected)], (cellgrid.height, cellgrid.width), cellgrid.transform, invert=True)
                if not mask.any():
                    mask = geometry_mask([mapping(projected)], (cellgrid.height, cellgrid.width), cellgrid.transform, invert=True, all_touched=True)
                if mask.any(): cells.append((ix, iy, cellgrid, mask))
        return cells

    def aoi_products(self, geometry, labels):
        """Cached cell-months the AOI uses, with provenance (the cache also holds every other area's cells)."""
        if not labels: return []
        cell_ids = [self.grid.cell_id(ix, iy) for ix, iy, _, _ in self.request_cells(geometry)]
        return self.db.cell_product_versions(
            self.S.grid.version, cell_ids, labels[0], labels[-1], self.product_hash, provenance=True)

    def ensure_request(self, geometry, labels, progress=lambda *args: None, today=None):
        cells = self.request_cells(geometry)
        if not cells: raise SpatialCacheError("The AOI does not overlap the India grid")
        # A cell is the cache unit: populate every 10 m pixel in each cell the
        # AOI touches so later AOIs in those cells can reuse the same imagery.
        pixels = int(self.S.grid.cell_size_m / self.S.grid.pixel_size)
        full = pixels * pixels
        if len(cells) * full * 100 / (1000*1000) > self.S.limits.max_aoi_km2 * 2:
            raise SpatialCacheError("The AOI intersects too many grid cells for one request")
        # Scene discovery must include the whole touched cells, not just the AOI.
        bboxes = [cellgrid.bounds_lonlat for _, _, cellgrid, _ in cells]
        bbox = (min(b[0] for b in bboxes), min(b[1] for b in bboxes),
                max(b[2] for b in bboxes), max(b[3] for b in bboxes))
        product_rows = self.db.cell_product_versions(
            self.S.grid.version,
            [self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells],
            labels[0],
            labels[-1],
            self.product_hash,
        ) if labels else []
        products = {(row["cell_id"], row["month"]): row for row in product_rows}
        stored = self._cells_with_files({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells
                                         if any((self.grid.cell_id(ix, iy), label) not in products for label in labels)})
        block_cells, workers = block_settings(self.S)
        result_status = {}
        total = max(1, len(cells)*len(labels)); done = 0
        for label in labels:
            whole = []; partial = []; month_states = []
            for ix, iy, cellgrid, _aoi_mask in cells:
                cid = self.grid.cell_id(ix, iy)
                progress("cache_check", done, total, f"{label} {cid}")
                # A completed cell-month is represented in SQLite by its
                # covered-pixel count, so a repeat request opens no raster.
                row = products.get((cid, label))
                retry_unavailable = row and row["status"] == "no_imagery" and retry_no_imagery(label, today)
                if row and not retry_unavailable and int(row["covered_pixels"] or 0) >= full and self._is_stored(cid, label, row["storage_path"]):
                    month_states.append(row["status"]); done += 1
                    continue
                group = self._open_group(cid, label) if not retry_unavailable and (row or cid in stored) else None
                if group is None:
                    whole.append((ix, iy, cid))
                    continue
                arrays, coverage = self._read_group(group)
                if row is None and np.all(coverage):
                    row = self._index_compatible_group(cid, label, group)
                    if not (row["status"] == "no_imagery" and retry_no_imagery(label, today)):
                        month_states.append(row["status"]); done += 1
                        continue
                    whole.append((ix, iy, cid))
                elif coverage.all():
                    month_states.append(row["status"]); done += 1
                else:
                    partial.append((cid, cellgrid, arrays, coverage, ~coverage))
            if whole or partial:
                first, last = month_bounds(label)
                progress("gee_discovery", done, total, f"{label} Earth Engine scene discovery")
                scenes, skipped = self.discover(bbox, first, last)
                if scenes and self.product == "vegetation":
                    self.db.log_scenes(scenes)
                for cid, cellgrid, arrays, coverage, missing in partial:
                    month_states.append(self._process_missing(
                        cid, label, cellgrid, arrays, coverage, missing, scenes, skipped, progress, done, total))
                    done += 1
                blocks = group_cells(whole, block_cells)
                started = 0

                def on_start(_block):
                    nonlocal started
                    started += 1
                    if scenes:
                        progress("cache", done, total, f"{label} block {started}/{len(blocks)} Earth Engine monthly metrics")

                def on_done(_block, records):
                    nonlocal done
                    self._index_records(label, records)
                    month_states.extend(record["status"] for record in records)
                    done += len(records)

                run_parallel(blocks, lambda block: self._fetch_block(label, block, scenes, skipped), workers, on_start, on_done)
            if any(s in ("valid", "partial") for s in month_states): result_status[label] = "valid"
            elif month_states and all(s == "no_imagery" for s in month_states): result_status[label] = "no_imagery"
            elif month_states and all(s == "all_invalid" for s in month_states): result_status[label] = "all_invalid"
            elif "failed" in month_states: result_status[label] = "failed"
            else: result_status[label] = "not_downloaded"
        return result_status

    def _read_source(self, scenes, grid):
        valid_classes = tuple(self.S.data_source.valid_scl_classes) if self.product == "vegetation" else ()
        return self.read_month(scenes, grid, valid_classes, int(self.S.processing.read_retries))

    def _fetch_block(self, label, block, scenes, skipped):
        """Download uncached cells together and write each one's cell-month files; returns their index records."""
        t0 = time.time()
        pixels = int(self.S.grid.cell_size_m / self.S.grid.pixel_size)
        coverage = np.ones((pixels, pixels), dtype=bool)
        if scenes:
            parts = fetch_splitting(block, lambda cells: self._read_source(scenes, block_grid(self.S, cells)))
        else:
            parts = [(block, None)]
        written = []
        for cells, source in parts:
            with timed_operation("Cache write", "Cache"):
                for cell in cells:
                    if source is None:
                        arrays = {name: np.full(coverage.shape, fill, dtype=np.dtype(dtype))
                                  for name, (dtype, fill) in self.vars.items()}
                        entries = []
                    else:
                        result, entries = source
                        window = cell_slices(cells, cell, pixels)
                        arrays = {name: np.ascontiguousarray(result[name][window]) for name in self.vars}
                        if len(cells) > 1:
                            entries = self._cell_entries(entries, arrays)
                    written.append(self._write_product(cell[2], label, arrays, coverage, scenes, skipped, entries))
        seconds = (time.time() - t0) / max(1, len(written))
        return [{**record, "seconds": seconds} for record in written]

    def _cell_entries(self, entries, arrays):
        """Scene entries describe the whole block; restate whether this cell had any valid observation."""
        fraction = float(self._valid_pixels(arrays).mean())
        return [{**entry, "status": "ok" if fraction else "all_invalid", "valid_fraction": round(fraction, 4)}
                if entry["status"] in ("ok", "all_invalid") else entry for entry in entries]

    def _valid_pixels(self, arrays):
        counts = arrays[self.valid_count_name]
        return (counts != COUNT_NODATA) & (counts > 0) if self.product == "water" else counts > 0

    def _write_product(self, cell_id, label, arrays, coverage, scenes, skipped, entries):
        """Write one cell-month raster and return its index record."""
        warnings = [{"type":"skipped_scene", **x} for x in skipped]
        for entry in entries:
            if entry["status"] in ("failed", "all_invalid", "no_coverage"):
                warnings.append({"type":"scene_"+entry["status"], **{k: entry[k] for k in ("id", "reason", "date", "valid_fraction") if k in entry}})
        valid = int(np.count_nonzero(coverage & self._valid_pixels(arrays)))
        covered = int(coverage.sum())
        if not scenes: status = "no_imagery"
        elif not valid: status = "all_invalid"
        else: status = "partial" if valid / max(1, covered) < float(self.S.processing.partial_coverage_below) else "valid"
        meta = {"status": status, "covered_pixels": covered, "valid_pixels": valid}
        if self.product == "water":
            dates = [scene.datetime.date().isoformat() for scene in scenes]
            meta.update({
                "source_date_start": min(dates) if dates else None,
                "source_date_end": max(dates) if dates else None,
                "source_image_count": len(scenes),
            })
        self.write_cell(cell_id, label, arrays, coverage, meta)
        return {"cell_id": cell_id, "status": status, "storage_path": self.cell_path(cell_id, label),
                "covered_pixels": covered, "valid_pixels": valid,
                "scene_ids": sorted(scene.id for scene in scenes), "warnings": warnings}

    def _index_records(self, label, records):
        """Add written cell-months to the index, keeping the scenes and warnings of what they replace."""
        earlier = {row["cell_id"]: row for row in self.db.cell_product_versions(
            self.S.grid.version, [record["cell_id"] for record in records], label, label, self.product_hash, provenance=True)}
        for record in records:
            prior = earlier.get(record["cell_id"])
            if prior:
                record["scene_ids"] = sorted(set(json.loads(prior["scene_ids"])) | set(record["scene_ids"]))
                record["warnings"] = json.loads(prior["warnings"]) + record["warnings"]
        self.db.put_cell_products(self.S.grid.version, label, self.product_hash, records, product=self.product)

    def _process_missing(self, cell_id, label, cellgrid, arrays, coverage, missing, scenes, skipped,
                         progress=lambda *args: None, done=0, total=1):
        """Fill the missing pixels of a partly cached cell-month; its other pixels stay unchanged."""
        t0 = time.time(); entries = []
        if not scenes:
            for name, (_, fill) in self.vars.items(): arrays[name][missing] = fill
        else:
            rr, cc = np.where(missing); r0, r1 = int(rr.min()), int(rr.max())+1; c0, c1 = int(cc.min()), int(cc.max())+1
            subgrid = RegionGrid(cellgrid.crs, cellgrid.window_transform(r0, c0), c1-c0, r1-r0,
                cellgrid.pixel_size, cellgrid.geographic, cellgrid.bounds_lonlat, cellgrid.version, cellgrid.origin_m, cellgrid.cell_size_m)
            local_missing = missing[r0:r1, c0:c1]
            progress("cache", done, total, f"{label} {cell_id} Earth Engine monthly metrics")
            result, entries = self._read_source(scenes, subgrid)
            for name in self.vars: arrays[name][r0:r1, c0:c1][local_missing] = result[name][local_missing]
        coverage[missing] = True
        with timed_operation("Cache write", "Cache"):
            record = self._write_product(cell_id, label, arrays, coverage, scenes, skipped, entries)
        self._index_records(label, [{**record, "seconds": time.time() - t0}])
        return record["status"]


    def analysis_signature(self, geometry, labels):
        cells = self.request_cells(geometry)
        cell_ids = sorted({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
        products = self.db.cell_product_versions(self.S.grid.version, cell_ids, labels[0], labels[-1], self.product_hash) if labels else []
        payload = {"product_hash": self.product_hash, "months": labels,
                   "products": [[r["cell_id"], r["month"], r["status"], r["covered_pixels"], r["processed_at"]] for r in products]}
        import hashlib
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:20]


def labels_for_years(y0, y1, today=None):
    from .dates import last_complete_label
    last = last_complete_label(today)
    return [f"{year}-{month:02d}" for year in range(y0, y1+1) for month in range(1,13)
            if f"{year}-{month:02d}" <= last]
