"""Test fixtures: a tiny region (~2 km, ~100x90 px) and synthetic Sentinel-2-like scenes stored in UTM 43N (as real data is),
so every test exercises real reprojection onto the EPSG:7755 grid. SYNTHETIC data - never presented as real imagery."""
import datetime as dt, numpy as np, rasterio
from rasterio.transform import from_origin
from pyproj import Transformer
from terrapulse.settings import load
from terrapulse.grid import build_grid
from terrapulse.ingest import SceneRef

def make_settings(tmp_path, **ov):
    base = {"paths": {"data_dir": str(tmp_path / "data")}, "cache": {"mode": "legacy"},
            "region": {"center_lonlat": [74.28, 23.84], "size_km": 2},
            "grid": {"pixel_size": 10}, "data_source": {"provider": "stac", "start_year": 2020}, "processing": {"workers": 2, "read_retries": 0},
            "climatology": {"request_timeout_seconds": 60}}
    for k, v in ov.items(): base.setdefault(k, {}).update(v)
    return load(overrides=base).ensure_dirs()

from terrapulse.synthetic import make_scene

def discover_from(scenes):
    def f(bbox, start, end): return [s for s in scenes if start <= s.datetime.date() <= end], []
    return f

# DN pairs giving NDVI: red=2000,nir=4000 -> 0.5 ; red 5000,nir 6000 -> 0.0909 ; red 2000, nir 8000 -> 0.75 ; red 2500 nir 7500 -> 0.6
GREEN_SEQ = [(5000, 6000), (2000, 8000), (2500, 7500)]       # NDVI ~0.09, 0.75, 0.60  -> max .75 amp .66 two obs>0.4 => vegetation
def veg_month(tmp, S, prefix, year, month):
    return [make_scene(tmp, f"{prefix}{i}", S, r, n, 4, dt.date(year, month, 1 + 5 * i)) for i, (r, n) in enumerate(GREEN_SEQ)]
