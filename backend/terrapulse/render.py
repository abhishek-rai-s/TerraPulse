"""Colour ramps, legends and map-image rendering."""
from __future__ import annotations
import io
import numpy as np
from PIL import Image
from pyproj import Transformer
from rasterio.transform import Affine, array_bounds
from rasterio.warp import reproject, Resampling, calculate_default_transform

RAMP_NDVI = [(-.1, (166, 134, 96)), (.1, (214, 200, 160)), (.3, (200, 214, 120)), (.5, (110, 170, 80)), (.7, (40, 120, 60)), (.9, (10, 70, 40))]
RAMP_INT = [(0, (236, 232, 218)), (3, (190, 210, 140)), (6, (110, 170, 80)), (9, (40, 120, 60)), (12, (10, 70, 40))]
CLASS_COL = {0: (217, 201, 157, 255), 1: (75, 150, 94, 255)}
ANNUAL_CATEGORY_ITEMS = [
    {"value": 0, "label": "No season", "key": "no_season_km2", "color": "#d9c99d"},
    {"value": 1, "label": "Single season", "key": "single_season_km2", "color": "#c7dfa3"},
    {"value": 2, "label": "Double seasons", "key": "double_seasons_km2", "color": "#8fbd68"},
    {"value": 3, "label": "Triple seasons", "key": "triple_seasons_km2", "color": "#4b965e"},
    {"value": 4, "label": "All year", "key": "all_year_km2", "color": "#185c3a"},
]
hexc = lambda c: "#%02x%02x%02x" % c

def ramp(v, stops):
    xs = [s[0] for s in stops]; out = np.zeros(v.shape + (4,), np.uint8); out[..., 3] = 255
    for c in range(3): out[..., c] = np.interp(v, xs, [s[1][c] for s in stops])
    return out

def class_layer(cls, title):
    rgba = np.zeros(cls.shape + (4,), np.uint8)
    for k, c in CLASS_COL.items(): rgba[cls == k] = c
    return rgba, {"title": title, "type": "classes", "items": [{"label": "Vegetation", "color": hexc(CLASS_COL[1][:3])}, {"label": "Non-vegetation", "color": hexc(CLASS_COL[0][:3])}, {"label": "No valid data", "color": None}]}


def annual_category_layer(categories, title):
    rgba = np.zeros(categories.shape + (4,), np.uint8)
    items = []
    for item in ANNUAL_CATEGORY_ITEMS:
        color = tuple(int(item["color"][i:i + 2], 16) for i in (1, 3, 5))
        rgba[categories == item["value"]] = (*color, 255)
        items.append({"label": item["label"], "color": item["color"]})
    return rgba, {"title": title, "type": "classes", "items": items + [{"label": "No data", "color": None}]}

def ndvi_layer(v, title):
    rgba = ramp(np.nan_to_num(v), RAMP_NDVI); rgba[~np.isfinite(v)] = 0
    return rgba, {"title": title, "type": "ramp", "min": -0.1, "max": 0.9, "unit": "NDVI", "stops": [[a, hexc(c)] for a, c in RAMP_NDVI]}

def frequency_layer(f, title):
    rgba = ramp(np.nan_to_num(f) * 12, RAMP_INT); rgba[~np.isfinite(f)] = 0
    return rgba, {"title": title, "type": "ramp", "min": 0, "max": 1, "unit": "share of valid months with vegetation", "stops": [[a / 12, hexc(c)] for a, c in RAMP_INT]}

def intensity_layer(v, title):
    rgba = ramp(np.clip(v, 0, 12).astype(float), RAMP_INT); rgba[v < 0] = 0
    return rgba, {"title": title, "type": "ramp", "min": 0, "max": 12, "unit": "months with vegetation", "stops": [[a, hexc(c)] for a, c in RAMP_INT]}

def to_png_mercator(rgba, crs, transform: Affine, max_side=1600):
    """Warp to EPSG:3857 so a Leaflet ImageOverlay aligns exactly -> (png bytes, [[south, west], [north, east]])."""
    H, W = rgba.shape[:2]
    dst_t, dw, dh = calculate_default_transform(crs, "EPSG:3857", W, H, *array_bounds(H, W, transform))
    s = max(dw, dh) / max_side
    if s > 1: dw, dh = int(dw / s), int(dh / s); dst_t = dst_t * Affine.scale(s, s)
    out = np.zeros((dh, dw, 4), np.uint8)
    for b in range(4): reproject(rgba[..., b], out[..., b], src_transform=transform, src_crs=crs, dst_transform=dst_t, dst_crs="EPSG:3857", resampling=Resampling.nearest)
    bx = array_bounds(dh, dw, dst_t); t = Transformer.from_crs(3857, 4326, always_xy=True)
    w, s_ = t.transform(bx[0], bx[1]); e, n = t.transform(bx[2], bx[3])
    buf = io.BytesIO(); Image.fromarray(out, "RGBA").save(buf, "PNG", optimize=True)
    return buf.getvalue(), [[s_, w], [n, e]]
