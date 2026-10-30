"""SYNTHETIC scenes for tests and the offline smoke test. Never real imagery."""
import datetime as dt, numpy as np, rasterio
from rasterio.transform import from_origin
from pyproj import Transformer
from .grid import build_grid
from .ingest import SceneRef

def make_scene(tmp, name, S, red_dn, nir_dn, scl, date, half=False, cloud=5.0):
    g = build_grid(S); w, s, e, n = g.bounds
    tr = Transformer.from_crs(g.crs, 32643, always_xy=True); pts = [tr.transform(x, y) for x in (w, e) for y in (s, n)]
    x0 = np.floor(min(p[0] for p in pts) / 10) * 10 - 200; x1 = np.ceil(max(p[0] for p in pts) / 10) * 10 + 200
    y0 = np.floor(min(p[1] for p in pts) / 10) * 10 - 200; y1 = np.ceil(max(p[1] for p in pts) / 10) * 10 + 200
    W, H = int((x1 - x0) / 10), int((y1 - y0) / 10)
    red = np.full((H, W), red_dn, np.uint16); nir = np.full((H, W), nir_dn, np.uint16)
    if half: red[:, W // 2:] = 0; nir[:, W // 2:] = 0
    scl_a = np.full(((H + 1) // 2, (W + 1) // 2), scl, np.uint8); paths = {}
    for k, arr, res in (("red", red, 10), ("nir", nir, 10), ("scl", scl_a, 20)):
        p = str(tmp / f"{name}_{k}.tif")
        with rasterio.open(p, "w", driver="GTiff", height=arr.shape[0], width=arr.shape[1], count=1, dtype=arr.dtype, crs="EPSG:32643",
                           transform=from_origin(x0, y1, res, res), nodata=0) as d: d.write(arr, 1)
        paths[k] = p
    return SceneRef(name, dt.datetime(date.year, date.month, date.day, 5, 30), cloud, paths["red"], paths["nir"], paths["scl"], 1e-4, -0.1)

