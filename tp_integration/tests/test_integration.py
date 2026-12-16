"""End-to-end test: simulated legacy GeoTIFF cache + simulated EE, with
pixel types whose correct answer is known."""
import os, shutil, sys
import numpy as np
import rasterio

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from intensity import engine, service

TMP = "/tmp/tp_int"
shutil.rmtree(TMP, ignore_errors=True)
os.makedirs(TMP)
st = open(os.path.join(ROOT, "settings_intensity.toml")).read()
st = st.replace('cache_dir     = "cache/intensity"', 'cache_dir = "%s/cache"' % TMP)
st = st.replace('path_template      = "cache/monthly/{year}/{month:02d}/{cell_id}.tif"',
                'path_template = "%s/legacy/{year}/{month:02d}/{cell_id}.tif"' % TMP)
open(TMP + "/settings.toml", "w").write(st)
cfg = service.init(TMP + "/settings.toml", init_ee=False)
T, N = cfg.tile_px, cfg.fetch_block
engine.lulc_years = lambda cfg: list(range(2017, 2025))

# pixel types -> expected annual seasons
#  0 crop: green Jan, Feb, Jul-Sep, Nov       -> 3 (winter, monsoon, post-monsoon)
#  1 evergreen: green every month             -> 4
#  2 bare                                     -> 0
#  3 cloud: no observations                   -> no data (9)
#  4 noise: bare + ONE bright obs in May      -> 0   (was 1 with the max-only rule)
#  5 single: only 1 obs all year, Jul, green  -> 1
EXPECT = {0: 3, 1: 4, 2: 0, 3: 9, 4: 0, 5: 1}

def synth(year, cell):
    rng = np.random.default_rng(abs(hash((year, cell))) % 2**32)
    typ = rng.integers(0, 6, (T, T))
    mx = np.full((12, T, T), 0.25, np.float32)
    nv = np.full((12, T, T), 3, np.float32)
    na = np.zeros((12, T, T), np.float32)
    for mo in (1, 2, 7, 8, 9, 11):
        mx[mo - 1][typ == 0] = 0.70; na[mo - 1][typ == 0] = 3
    mx[:, typ == 1] = 0.75; na[:, typ == 1] = 3
    mx[:, typ == 3] = np.nan; nv[:, typ == 3] = 0
    mx[4][typ == 4] = 0.60; nv[4][typ == 4] = 4; na[4][typ == 4] = 1
    mx[:, typ == 5] = np.nan; nv[:, typ == 5] = 0
    mx[6][typ == 5] = 0.60; nv[6][typ == 5] = 1; na[6][typ == 5] = 1
    return mx, nv, na, typ

aoi = {"type": "Polygon", "coordinates": [[[75.80, 30.85], [75.85, 30.85],
                                           [75.85, 30.90], [75.80, 30.90], [75.80, 30.85]]]}
cells = service.cells_for(aoi)

# legacy cache 2019-2021: one 3-band GeoTIFF per cell-month
for y in (2019, 2020, 2021):
    for c in cells:
        mx, nv, na, _ = synth(y, c)
        for m in range(12):
            p = "%s/legacy/%d/%02d/%d_%d.tif" % (TMP, y, m + 1, c[0], c[1])
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with rasterio.open(p, "w", driver="GTiff", width=T, height=T, count=3,
                               dtype="float32", crs=cfg.grid_crs, nodata=-9999,
                               transform=engine.tile_transform(c, cfg)) as ds:
                ds.write(np.stack([np.where(np.isnan(mx[m]), -9999, mx[m]), nv[m], na[m]]))
                for i, n in enumerate(("max_ndvi", "n_valid", "n_above")):
                    ds.set_band_description(i + 1, n)

ee_calls = []
engine._ee_region = lambda b, cfg: b
engine.ee_year_image = lambda y, r, cfg: ("ndvi", y, r)
engine.ee_crop_image = lambda y, r, cfg: ("crop", y, r)
def fake_block(image, b, cfg):
    kind, year, _ = image
    ee_calls.append((kind, year, b))
    out = None
    for (cx, cy) in engine.cells_of_block(b, cfg):
        i, j = cx - b[0] * N, cy - b[1] * N
        if kind == "crop":
            sub = np.ones((1, T, T), np.uint8)          # all cropland
        else:
            mx, nv, na, _ = synth(year, (cx, cy))
            sub = engine.from_monthly(mx, nv, na)
        if out is None:
            out = np.zeros((sub.shape[0], T * N, T * N), np.uint8)
        r0 = (N - 1 - j) * T
        out[:, r0:r0 + T, i * T:(i + 1) * T] = sub
    return out
engine.compute_block = fake_block

res = service.run(aoi, 2019, 2025, out_dir=TMP + "/out", prefix="aoi", progress=print)
assert all(c[1] >= 2022 for c in ee_calls if c[0] == "ndvi"), "legacy years were fetched"

# rule check on every pixel of every cell, legacy (2020) and EE (2024) years
bad = 0
for y in (2020, 2024):
    for c in cells:
        cl = engine.classify(engine._load(engine._path(cfg.ndvi_dir, y, c)), cfg)
        typ = synth(y, c)[3]
        for k, e in EXPECT.items():
            bad += int((cl["annual"][typ == k] != e).sum())
        bad += int((cl["months"][4][typ == 4] != 0).sum())      # noisy May not vegetated
print("rule check: wrong pixels =", bad)
assert bad == 0

s = res["summary"]
print("2020:", {k: round(v, 1) if isinstance(v, float) else v for k, v in s[2020].items()
               if k in ("cropland_ha", "cropped_ha", "multi_season_ha", "fallow_ha",
                        "cropland_no_data_ha", "cropping_intensity")})
print("files:", all(os.path.exists(v) for v in res["files"].values()))
print("ALL OK")
