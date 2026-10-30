"""Regional monthly Zarr store: (time, y, x) arrays on the fixed grid, one chunk row per month."""
from __future__ import annotations
import numpy as np, zarr
from numcodecs import Blosc
from .core import NODATA_I16

VARS = {"max_ndvi": ("int16", NODATA_I16), "min_ndvi": ("int16", NODATA_I16), "n_valid": ("uint8", 0), "n_above": ("uint8", 0)}
SCHEMA = 1

class StoreError(ValueError): pass
class StoreMismatch(RuntimeError): pass

def label_index(label, start_year):
    y, m = int(label[:4]), int(label[5:7]); return (y - start_year) * 12 + m - 1
def index_label(i, start_year): return f"{start_year + i // 12:04d}-{i % 12 + 1:02d}"
def months_between(a, b):
    ya, ma, yb, mb = int(a[:4]), int(a[5:]), int(b[:4]), int(b[5:]); out = []
    while (ya, ma) <= (yb, mb):
        out.append(f"{ya:04d}-{ma:02d}"); ma += 1
        if ma == 13: ya, ma = ya + 1, 1
    return out


class RegionStore:
    def __init__(self, S, grid):
        self.S, self.grid, self.path, self.start_year = S, grid, S.store_path, S.data_source.start_year; self.g = None

    def open(self, through_label: str, create=True):
        need = label_index(through_label, self.start_year) + 1
        if need < 1: raise StoreError(f"{through_label} is before start_year {self.start_year}")
        if (self.path / ".zgroup").exists():
            self.g = zarr.open_group(str(self.path), mode="a", zarr_format=2); a = self.g.attrs
            if a.get("store_hash") != self.S.store_hash or a.get("start_year") != self.start_year or a.get("shape_hw") != [self.grid.height, self.grid.width]:
                raise StoreMismatch("The stored data was built with different region/grid/data-source settings than config/settings.toml now has. "
                                    "Revert the setting, or rebuild with scripts\\bootstrap.ps1 -Rebuild (this deletes the downloaded data).")
        elif create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.g = zarr.open_group(str(self.path), mode="w", zarr_format=2)
            self.g.attrs.update({"schema_version": SCHEMA, "store_hash": self.S.store_hash, "start_year": self.start_year, "crs": self.grid.crs,
                                 "grid_version": self.grid.grid_version, "grid_origin_m": list(self.grid.grid_origin), "cell_size_m": self.grid.cell_size_m,
                                 "transform": list(self.grid.transform)[:6], "shape_hw": [self.grid.height, self.grid.width], "pixel_size": self.grid.pixel_size,
                                 "bounds_lonlat": list(self.grid.bounds_lonlat), "scale": 1e-4, "nodata_int16": NODATA_I16, "valid_scl_classes": list(self.S.data_source.valid_scl_classes),
                                 "high_ndvi_threshold": self.S.ndvi.high_ndvi_threshold, "max_cloud_percent": self.S.data_source.max_cloud_percent})
            cs = min(self.S.processing.chunk_size, self.grid.height, self.grid.width)
            comp = Blosc(cname="zstd", clevel=int(self.S.processing.compression_level), shuffle=Blosc.BITSHUFFLE)
            for name, (dt, fill) in VARS.items():
                self.g.create_array(name, shape=(need, self.grid.height, self.grid.width), chunks=(1, min(cs, self.grid.height), min(cs, self.grid.width)), dtype=dt, fill_value=fill, compressors=comp)
        else: raise StoreError("store does not exist yet")
        self.ensure_length(need); return self

    @property
    def n_months(self): return self.g["max_ndvi"].shape[0]
    def ensure_length(self, n):
        for name in VARS:
            arr = self.g[name]
            if arr.shape[0] < n: arr.resize((n, *arr.shape[1:]))
    def idx(self, label):
        i = label_index(label, self.start_year)
        if not 0 <= i < self.n_months: raise StoreError(f"month {label} is outside the store ({index_label(0, self.start_year)}..{index_label(self.n_months-1, self.start_year)})")
        return i

    def write_month(self, label, arrs):
        if not isinstance(arrs, dict): raise StoreError(f"write_month expects a dict of 2-D arrays keyed {sorted(VARS)}, got {type(arrs).__name__}")
        if set(arrs) != set(VARS): raise StoreError(f"write_month keys must be {sorted(VARS)}, got {sorted(arrs)}")
        hw = (self.grid.height, self.grid.width); i = self.idx(label)
        for name, (dt, _) in VARS.items():
            a = arrs[name]
            if np.shape(a) != hw: raise StoreError(f"{name}: shape {np.shape(a)} != grid {hw}")
            if np.asarray(a).dtype != np.dtype(dt): raise StoreError(f"{name}: dtype {np.asarray(a).dtype} != {dt}")
        for name in VARS: self.g[name][i] = arrs[name]

    def read(self, label, name, win=None):
        i = self.idx(label)
        if win is None: return self.g[name][i]
        r0, r1, c0, c1 = win; return self.g[name][i, r0:r1, c0:c1]
    def read_all(self, label, win=None): return {n: self.read(label, n, win) for n in VARS}
