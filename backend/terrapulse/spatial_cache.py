"""On-demand, pixel-coverage-aware 1 km cell-month vegetation cache."""
from __future__ import annotations

import datetime as dt
import json
import math
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import shapely
import zarr
from numcodecs import Blosc
from rasterio.features import geometry_mask
from rasterio.transform import Affine
from shapely.geometry import box, mapping, shape
from shapely.ops import unary_union

from .core import MonthAccumulator, NODATA_I16
from .fetch import make_discover, month_bounds
from .grid import RegionGrid, build_cell_grid
from .ingest import read_day
from .store import VARS


class SpatialCacheError(RuntimeError):
    pass


class CellRasterStore:
    """Sparse Zarr groups, with one 100 x 100 raster per requested cell and month."""

    def __init__(self, S, db, grid, discover_fn=None):
        self.S, self.db, self.grid = S, db, grid
        self.product_hash = S.store_hash
        self.root = S.store_path.parent / "vegetation" / S.grid.version / self.product_hash
        self.discover = discover_fn or make_discover(S)
        if S.data_source.provider == "gee":
            from .gee import read_month_gee
            self.read_month = lambda scenes, grid, classes, retries=0: read_month_gee(S, scenes, grid, classes, retries)
            self.read_day = None
        else:
            self.read_month = None
            # Resolve the module function at call time so existing test and
            # deployment adapters can monkeypatch the STAC boundary.
            self.read_day = None
        self._write_lock = threading.Lock()
        self.g = SimpleNamespace(attrs={"store_hash": self.product_hash, "crs": grid.crs,
            "grid_version": S.grid.version, "grid_origin_m": list(S.grid.origin_m),
            "cell_size_m": S.grid.cell_size_m, "pixel_size": S.grid.pixel_size,
            "storage": "sparse-cell-month", "product_hash": self.product_hash})

    def cell_path(self, cell_id, label):
        year, month = label.split("-")
        return self.root / cell_id / year / f"{month}.zarr"

    def _open_group(self, cell_id, label):
        path = self.cell_path(cell_id, label)
        candidates = [path]
        if path.parent.exists():
            candidates.extend(sorted(path.parent.glob(path.name + ".old-*"), reverse=True))
        # GEE project IDs select the billing/auth context and do not change
        # pixels. Allow compatible GEE products from earlier project hashes to
        # be read in place, without copying large Zarr trees.
        if self.S.data_source.provider == "gee" and self.root.parent.exists():
            candidates.extend(root / cell_id / label[:4] / f"{label[5:]}.zarr"
                              for root in self.root.parent.iterdir()
                              if root.is_dir() and root != self.root)
        for candidate in candidates:
            if not (candidate / ".zgroup").exists():
                continue
            try:
                group = zarr.open_group(str(candidate), mode="r", zarr_format=2)
                if group.attrs.get("product_hash") == self.product_hash or self._compatible_gee_group(group):
                    return group
            except (OSError, ValueError, zarr.errors.ZarrError):
                continue
        return None

    def _compatible_gee_group(self, group):
        attrs = group.attrs
        return (self.S.data_source.provider == "gee"
                and attrs.get("product_hash") != self.product_hash
                and attrs.get("source_provider") == "gee"
                and attrs.get("source_collection") == self.S.data_source.gee_collection
                and attrs.get("grid_version") == self.S.grid.version
                and attrs.get("processing_version") == "gee_monthly_metrics_v1"
                and attrs.get("valid_scl_classes") == list(self.S.data_source.valid_scl_classes)
                and float(attrs.get("high_ndvi_threshold", -1)) == float(self.S.ndvi.high_ndvi_threshold)
                and attrs.get("band_names") == list(VARS))

    def read_cell(self, cell_id, label):
        group = self._open_group(cell_id, label)
        h = int(self.S.grid.cell_size_m / self.S.grid.pixel_size)
        if group is None:
            arrays = {k: np.full((h, h), fill, dtype=np.dtype(dtype)) for k, (dtype, fill) in VARS.items()}
            return arrays, np.zeros((h, h), dtype=bool)
        arrays = {name: np.asarray(group[name][:]) for name in VARS}
        return arrays, np.asarray(group["coverage"][:], dtype=bool)

    def write_cell(self, cell_id, label, arrays, coverage, metadata):
        path = self.cell_path(cell_id, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        stage = path.with_name(path.name + ".stage-" + uuid.uuid4().hex)
        comp = Blosc(cname="zstd", clevel=int(self.S.processing.compression_level), shuffle=Blosc.BITSHUFFLE)
        try:
            group = zarr.open_group(str(stage), mode="w", zarr_format=2)
            provider = self.S.data_source.provider
            collection = (self.S.data_source.gee_collection if provider == "gee" else self.S.data_source.collection)
            group.attrs.update({"cell_id": cell_id, "grid_version": self.S.grid.version,
                "crs": self.S.grid.crs, "origin_m": list(self.S.grid.origin_m),
                "cell_size_m": self.S.grid.cell_size_m, "pixel_size": self.S.grid.pixel_size,
                "month": label, "product_hash": self.product_hash,
                "source_provider": provider, "source_collection": collection,
                "processing_version": "gee_monthly_metrics_v1" if provider == "gee" else "stac_daily_accumulator_v1",
                "band_names": list(VARS), "band_dtypes": {k: v[0] for k, v in VARS.items()},
                "band_nodata": {k: v[1] for k, v in VARS.items()},
                "ndvi_encoding_scale": 10000, "valid_scl_classes": list(self.S.data_source.valid_scl_classes),
                "high_ndvi_threshold": float(self.S.ndvi.high_ndvi_threshold), **metadata})
            for name in VARS:
                group.create_array(name, data=arrays[name], chunks=(100, 100), compressors=comp)
            group.create_array("coverage", data=coverage.astype(np.uint8), chunks=(100, 100), compressors=comp)
            # The stage is a complete replacement group. Rename keeps readers from seeing a partial Zarr group.
            with self._write_lock:
                backup = path.with_name(path.name + ".old-" + uuid.uuid4().hex)
                if path.exists(): path.rename(backup)
                try: stage.rename(path)
                except BaseException:
                    if backup.exists() and not path.exists(): backup.rename(path)
                    raise
                if backup.exists():
                    import shutil
                    shutil.rmtree(backup, ignore_errors=True)
        finally:
            if stage.exists():
                import shutil
                shutil.rmtree(stage, ignore_errors=True)

    def read_all(self, label, win=None):
        if win is None: raise SpatialCacheError("Sparse reads require an explicit raster window")
        r0, r1, c0, c1 = win
        out = {name: np.full((r1-r0, c1-c0), fill, dtype=np.dtype(dtype)) for name, (dtype, fill) in VARS.items()}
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
        for item in cached:
            cx, cy = item["cell_x"], item["cell_y"]
            group = self._open_group(item["cell_id"], label)
            if group is None: continue
            row_positions, col_positions = np.flatnonzero(iy == cy), np.flatnonzero(ix == cx)
            if not len(row_positions) or not len(col_positions): continue
            local_cols = np.floor((xc[col_positions]-(ox+cx*cell))/res).astype(int)
            local_rows = np.floor(((oy+(cy+1)*cell)-yc[row_positions])/res).astype(int)
            for name in VARS:
                tile = np.asarray(group[name][np.ix_(local_rows, local_cols)])
                out[name][np.ix_(row_positions, col_positions)] = tile
        return out

    def request_cells(self, geometry):
        geom = shape(geometry); projected = self.grid.to_grid(geom)
        r0, r1, c0, c1 = self.grid.window_for_bounds(projected.bounds)
        res, cell = self.grid.pixel_size, self.grid.cell_size_m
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

    def ensure_request(self, geometry, labels, progress=lambda *args: None):
        cells = self.request_cells(geometry)
        if not cells: raise SpatialCacheError("The AOI does not overlap the India grid")
        # A cell is the cache unit: populate every 10 m pixel in each cell the
        # AOI touches so later AOIs in those cells can reuse the same imagery.
        full_cell = np.ones((int(self.S.grid.cell_size_m / self.S.grid.pixel_size),) * 2, dtype=bool)
        required = len(cells) * int(full_cell.sum())
        if required * 100 / (1000*1000) > self.S.limits.max_aoi_km2 * 1.25:
            raise SpatialCacheError("The AOI intersects too many grid cells for one request")
        # Scene discovery must include the whole touched cells, not just the AOI.
        bboxes = [cellgrid.bounds_lonlat for _, _, cellgrid, _ in cells]
        bbox = (min(b[0] for b in bboxes), min(b[1] for b in bboxes),
                max(b[2] for b in bboxes), max(b[3] for b in bboxes))
        discover = self.discover
        result_status = {}
        total = max(1, len(cells)*len(labels)); done = 0
        for label in labels:
            tasks = []; month_states = []
            for ix, iy, cellgrid, _aoi_mask in cells:
                requested = full_cell
                done += 1; progress("cache_check", done, total, f"{label} {self.grid.cell_id(ix, iy)}")
                cid = self.grid.cell_id(ix, iy)
                # A completed cell-month is represented in SQLite by its
                # covered-pixel count. Avoid opening and decompressing all five
                # Zarr arrays just to discover that a repeat request is a hit.
                row = self.db.get_cell_product(self.S.grid.version, cid, label, self.product_hash)
                if row and int(row["covered_pixels"] or 0) >= full_cell.size and self._open_group(cid, label):
                    month_states.append(row["status"])
                    continue
                arrays, coverage = self.read_cell(cid, label)
                missing = requested & ~coverage
                if not missing.any():
                    group = self._open_group(cid, label)
                    if row is None and group is not None:
                        old_hash = group.attrs.get("product_hash")
                        old_row = self.db.get_cell_product(self.S.grid.version, cid, label, old_hash) if old_hash else None
                        if old_row:
                            self.db.put_cell_product(self.S.grid.version, cid, label, self.product_hash,
                                old_row["status"], old_row["storage_path"], old_row["covered_pixels"],
                                old_row["valid_pixels"], json.loads(old_row["scene_ids"]),
                                json.loads(old_row["warnings"]), old_row["seconds"] or 0)
                            row = old_row
                    month_states.append(row["status"] if row else (group.attrs.get("status", "valid") if group else "valid"))
                    continue
                tasks.append((cid, cellgrid, arrays, coverage, missing))
            if tasks:
                first, last = month_bounds(label)
                scenes, skipped = discover(bbox, first, last)
                if scenes and self.S.data_source.provider == "gee":
                    self.db.log_scenes(scenes)
                for cid, cellgrid, arrays, coverage, missing in tasks:
                    status = self._process_missing(cid, label, cellgrid, arrays, coverage, missing, scenes, skipped, progress, done, total)
                    month_states.append(status)
            if any(s in ("valid", "partial") for s in month_states): result_status[label] = "valid"
            elif month_states and all(s == "no_imagery" for s in month_states): result_status[label] = "no_imagery"
            elif month_states and all(s == "all_invalid" for s in month_states): result_status[label] = "all_invalid"
            elif "failed" in month_states: result_status[label] = "failed"
            else: result_status[label] = "not_downloaded"
        return result_status

    def _process_missing(self, cell_id, label, cellgrid, arrays, coverage, missing, scenes, skipped,
                         progress=lambda *args: None, done=0, total=1):
        t0 = time.time(); by_day = {}; prior = self.db.get_cell_product(self.S.grid.version, cell_id, label, self.product_hash)
        for scene in scenes: by_day.setdefault(scene.datetime.date(), []).append(scene)
        if not by_day:
            for name, (_, fill) in VARS.items(): arrays[name][missing] = fill
            coverage[missing] = True
            status = "no_imagery"; warnings = [{"type":"skipped_scene", **x} for x in skipped]
            used = []
        else:
            rr, cc = np.where(missing); r0, r1 = int(rr.min()), int(rr.max())+1; c0, c1 = int(cc.min()), int(cc.max())+1
            subgrid = RegionGrid(cellgrid.crs, cellgrid.window_transform(r0, c0), c1-c0, r1-r0,
                cellgrid.pixel_size, cellgrid.geographic, cellgrid.bounds_lonlat, cellgrid.version, cellgrid.origin_m, cellgrid.cell_size_m)
            local_missing = missing[r0:r1, c0:c1]
            warnings = [{"type":"skipped_scene", **x} for x in skipped]
            if self.S.data_source.provider == "gee":
                progress("cache", done, total, f"{label} {cell_id} Earth Engine monthly metrics")
                result, entries = self.read_month(scenes, subgrid, tuple(self.S.data_source.valid_scl_classes),
                                                  int(self.S.processing.read_retries))
                for entry in entries:
                    if entry["status"] in ("failed", "all_invalid", "no_coverage"):
                        warnings.append({"type":"scene_"+entry["status"], **{k: entry[k] for k in ("id", "reason", "date", "valid_fraction") if k in entry}})
            else:
                acc = MonthAccumulator((subgrid.height, subgrid.width), self.S.ndvi.high_ndvi_threshold)
                done_days = 0
                gdal = {k: v for k, v in vars(self.S.processing.gdal).items()}
                for day, day_scenes in sorted(by_day.items()):
                    reader = self.read_day or read_day
                    values, entries = reader(day_scenes, subgrid, tuple(self.S.data_source.valid_scl_classes), gdal, int(self.S.processing.read_retries))
                    progress("cache", done, total, f"{label} {cell_id} {day}")
                    for entry in entries:
                        if entry["status"] in ("failed", "all_invalid", "no_coverage"):
                            warnings.append({"type": "scene_"+entry["status"], **{k: entry[k] for k in ("id", "reason", "date", "valid_fraction") if k in entry}})
                    if values is not None: acc.add(values); done_days += 1
                if done_days == 0: raise SpatialCacheError(f"No scene could be read for {cell_id} in {label}; the coverage was left missing")
                result = acc.result()
            for name in VARS: arrays[name][r0:r1, c0:c1][local_missing] = result[name][local_missing]
            coverage[missing] = True
            used = sorted(s.id for s in scenes)
        valid = int(np.count_nonzero(arrays["n_valid"][coverage] > 0)); fraction = valid / max(1, int(coverage.sum()))
        if valid:
            threshold = float(self.S.processing.partial_coverage_below)
            status = "partial" if fraction < threshold else "valid"
        else: status = "all_invalid" if by_day else "no_imagery"
        # Publish a full cell-month group; old covered pixels are copied forward unchanged.
        meta = {"status": status, "covered_pixels": int(coverage.sum()), "valid_pixels": int(np.count_nonzero(arrays["n_valid"]))}
        self.write_cell(cell_id, label, arrays, coverage, meta)
        if prior:
            used = sorted(set(json.loads(prior["scene_ids"])) | set(used))
            warnings = json.loads(prior["warnings"]) + warnings
        self.db.put_cell_product(self.S.grid.version, cell_id, label, self.product_hash, status,
            self.cell_path(cell_id, label), int(coverage.sum()), int(np.count_nonzero(arrays["n_valid"])), used, warnings, time.time()-t0)
        return status

    def coverage_signature(self, geometry, labels):
        cells = self.request_cells(geometry); rows = []
        for label in labels:
            for ix, iy, _, requested in cells:
                cid = self.grid.cell_id(ix, iy); row = self.db.get_cell_product(self.S.grid.version, cid, label, self.product_hash)
                rows.append([label, cid, int(requested.sum()), row["covered_pixels"] if row else 0, row["processed_at"] if row else None,
                             row["status"] if row else None])
        import hashlib
        return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:20]

    def analysis_signature(self, geometry, labels):
        cells = self.request_cells(geometry)
        cell_ids = sorted({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
        products = self.db.cell_product_versions(self.S.grid.version, cell_ids, labels[0], labels[-1], self.product_hash) if labels else []
        payload = {"product_hash": self.product_hash, "months": labels,
                   "products": [[r["cell_id"], r["month"], r["status"], r["covered_pixels"], r["processed_at"]] for r in products]}
        import hashlib
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:20]


def labels_for_years(y0, y1, today=None):
    from .fetch import last_complete_label
    last = last_complete_label(today)
    return [f"{year}-{month:02d}" for year in range(y0, y1+1) for month in range(1,13)
            if f"{year}-{month:02d}" <= last]
