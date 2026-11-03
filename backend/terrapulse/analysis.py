"""An analysis = pure, local computation on the downloaded store for a user-chosen AOI and year range. No network access."""
from __future__ import annotations
import csv, datetime as dt, io, json, logging, os, shutil, uuid, zipfile
from dataclasses import dataclass
from pathlib import Path
import numpy as np, rasterio
from rasterio import features
from rasterio.enums import Resampling
from shapely.geometry import shape, mapping, box
from shapely import set_precision
from pyproj import Geod
from . import __version__
from .core import classify, from_i16, CLASS_VEG, CLASS_NODATA
from .db import hash_json
from .dates import current_label
from .render import ANNUAL_CATEGORY_ITEMS, annual_category_layer, class_layer, ndvi_layer, to_png_mercator

log = logging.getLogger("terrapulse.analysis")
HAVE = ("valid", "partial", "all_invalid")           # months whose arrays hold data
VALID_DATA = ("valid", "partial")
class AnalysisError(ValueError): pass
class JobCancelled(RuntimeError): pass

def normalize_aoi(geometry: dict):
    try: g = shape(geometry)
    except Exception: raise AnalysisError("Could not read the area geometry")
    if g.is_empty or not g.is_valid: raise AnalysisError("The area is empty or invalid (e.g. its outline crosses itself). Redraw it.")
    if g.geom_type not in ("Polygon", "MultiPolygon"): raise AnalysisError("The area must be a polygon")
    g = set_precision(g, 1e-6); return mapping(g), hash_json(mapping(g)), list(g.bounds)

@dataclass
class Ctx:
    window: tuple; transform: object; mask: np.ndarray; row_area: np.ndarray; area_km2: float; clipped: bool; crs: str

    def wsum(self, a, where=None):
        m = self.mask if where is None else (self.mask & where)
        return float(a.sum(axis=1, dtype=np.float64, where=m) @ self.row_area)

def prepare(S, grid, geometry) -> Ctx:
    inter = supported_aoi(S, grid, geometry)
    gg = grid.to_grid(inter)
    r0, r1, c0, c1 = grid.window_for_bounds(gg.bounds); tr = grid.window_transform(r0, c0)
    mask = features.geometry_mask([mapping(gg)], (r1 - r0, c1 - c0), tr, invert=True)
    if not mask.any(): mask = features.geometry_mask([mapping(gg)], (r1 - r0, c1 - c0), tr, invert=True, all_touched=True)
    row_area = grid.row_area_km2(r0, r1, c0, c1); raster_area = float(mask.sum(axis=1) @ row_area)
    area = abs(Geod(ellps="WGS84").geometry_area_perimeter(inter)[0]) / 1e6
    if area > S.limits.max_aoi_km2: raise AnalysisError(f"The area is {area:,.0f} km2; the limit is {S.limits.max_aoi_km2:,} km2")
    original = shape(geometry)
    clipped = inter.area < original.area * (1 - 1e-6)
    return Ctx((r0, r1, c0, c1), tr, mask, row_area, raster_area, clipped, grid.crs)

def supported_aoi(S, grid, geometry):
    from .boundaries import load_india_geometry
    g = shape(geometry); india = load_india_geometry(S.boundary_path)
    inter = g.intersection(india).intersection(box(*grid.bounds_lonlat))
    if inter.is_empty or inter.area == 0: raise AnalysisError("The selected area is outside the downloaded region.")
    polys = [p for p in getattr(inter, "geoms", [inter]) if p.geom_type in ("Polygon", "MultiPolygon")]
    from shapely.ops import unary_union; inter = unary_union(polys)
    return inter

def season_of(S, month):
    for name, ms in S.seasons.items():
        if month in ms: return name
    return None

def year_months(year, today=None):
    last = current_label(today); return [f"{year}-{m:02d}" for m in range(1, 13) if f"{year}-{m:02d}" <= last]

def month_arrays(store, th, label, ctx):
    d = store.read_all(label, ctx.window); mx, mn = from_i16(d["max_ndvi"]), from_i16(d["min_ndvi"])
    cls, _ = classify(mx, mn, d["n_valid"], d["n_above"], th)
    return cls, mx, mn, d["n_valid"], d["n_above"]


def missing_data_reason(statuses, warnings=None, no_aoi_observations=False):
    if no_aoi_observations and any(status in ("valid", "partial") for status in statuses):
        return "Imagery was processed, but no valid observations intersected the selected area."
    if "failed" in statuses:
        reasons = []
        for warning in warnings or []:
            if warning.get("reason") and warning["reason"] not in reasons:
                reasons.append(warning["reason"])
        return "; ".join(reasons[:2]) or "Imagery retrieval or processing failed."
    if statuses and all(status == "no_imagery" for status in statuses):
        return "No imagery was published for this period."
    if statuses and all(status in ("no_imagery", "all_invalid") for status in statuses):
        return "No usable imagery: scenes were absent or all observations were cloud/quality masked."
    if statuses and all(status == "not_downloaded" for status in statuses):
        return "Imagery has not been processed for this period."
    if "not_downloaded" in statuses:
        return "Some imagery for this period has not been processed."
    return "No valid imagery observations are available for this period."


def new_season_acc(shape):
    return {"max_ndvi": np.full(shape, np.nan, np.float32), "min_ndvi": np.full(shape, np.nan, np.float32),
            "n_valid": np.zeros(shape, np.uint16), "n_above": np.zeros(shape, np.uint16),
            "vegetation_months": np.zeros(shape, np.uint8), "valid_months": np.zeros(shape, np.uint8)}


def add_season_month(acc, cls, mx, mn, n_valid, n_above):
    np.fmax(acc["max_ndvi"], mx, out=acc["max_ndvi"])
    np.fmin(acc["min_ndvi"], mn, out=acc["min_ndvi"])
    acc["n_valid"] += n_valid
    acc["n_above"] += n_above
    acc["vegetation_months"] += cls == CLASS_VEG
    acc["valid_months"] += cls != CLASS_NODATA


def season_class(acc, th):
    cls, _ = classify(acc["max_ndvi"], acc["min_ndvi"], acc["n_valid"], acc["n_above"], th)
    return cls


def season_arrays(store, th, labels, statuses, shape, ctx):
    acc = new_season_acc(shape)
    for label in labels:
        if statuses.get(label) in HAVE:
            cls, mx, mn, n_valid, n_above = month_arrays(store, th, label, ctx)
            add_season_month(acc, cls, mx, mn, n_valid, n_above)
    return acc


def annual_category_map(season_accs, th):
    accs = list(season_accs.values())
    if not accs: raise AnalysisError("No seasons are configured")
    shape = accs[0]["valid_months"].shape
    known = np.zeros(shape, np.uint8)
    vegetation = np.zeros(shape, np.uint8)
    for acc in accs:
        cls = season_class(acc, th)
        observed = cls != CLASS_NODATA
        known += observed
        vegetation += cls == CLASS_VEG
    categories = np.full(shape, CLASS_NODATA, np.uint8)
    categories[known > 0] = vegetation[known > 0]
    return categories


def annual_categories_from_store(S, store, th, year, statuses, shape, ctx, today=None):
    months = set(year_months(int(year), today))
    return annual_category_map({
        name: season_arrays(
            store, th, [f"{year}-{month:02d}" for month in season_months if f"{year}-{month:02d}" in months],
            statuses, shape, ctx,
        )
        for name, season_months in S.seasons.items()
    }, th)


def compute(S, grid, store, geometry, y0, y1, progress=lambda *a: None, today=None, statuses=None):
    th, ctx = S.thresholds(), prepare(S, grid, geometry)
    months_db = {label: {"month": label, "status": status, "warnings": "[]"}
                 for label, status in (statuses or {}).items()}
    all_months = [m for y in range(y0, y1 + 1) for m in year_months(y, today)]; total = len(all_months); n = 0
    if not any(months_db.get(m, {}).get("status") in HAVE + ("no_imagery",) for m in all_months):
        raise AnalysisError("No processed imagery is available for these years. Choose a period with completed months or retry when the data source is available.")
    monthly, seasonal, annual = [], [], []; px_total = ctx.wsum(np.ones(ctx.mask.shape, np.uint8))
    for year in range(y0, y1 + 1):
        shp = ctx.mask.shape; a_veg = np.zeros(shp, np.uint8); a_val = np.zeros(shp, np.uint8)
        s_acc = {k: {**new_season_acc(shp), "expected": 0} for k in S.seasons}
        for label in year_months(year, today):
            n += 1; progress("months", n, total, label); st = months_db.get(label); status = st["status"] if st else "not_downloaded"
            acc = s_acc.get(season_of(S, int(label[5:])))
            if acc is not None: acc["expected"] += 1
            warnings = json.loads(st["warnings"]) if st and st.get("warnings") else []
            row = {"month": label, "status": status, "vegetation_km2": None, "observed_pct": 0.0, "mean_valid_obs": None}
            if status in HAVE:
                cls, mx, mn, nv, nh = month_arrays(store, th, label, ctx); obs = cls != CLASS_NODATA
                row["observed_pct"] = round(100 * ctx.wsum(obs.astype(np.uint8)) / px_total, 2)
                if obs[ctx.mask].any():
                    row["vegetation_km2"] = round(ctx.wsum(cls == CLASS_VEG), 4)
                    row["mean_valid_obs"] = round(ctx.wsum(nv, obs) / ctx.wsum(obs.astype(np.uint8), obs), 2)
                a_val += obs; a_veg += (cls == CLASS_VEG)
                if acc is not None:
                    add_season_month(acc, cls, mx, mn, nv, nh)
            if row["vegetation_km2"] is None:
                row["status_reason"] = missing_data_reason([status], warnings, no_aoi_observations=status in HAVE)
            monthly.append(row)
        obs_a = a_val > 0; n_obs = ctx.wsum(obs_a.astype(np.uint8), obs_a)
        annual.append({"year": year, "vegetation_months_mean": round(ctx.wsum(a_veg, obs_a) / n_obs, 2) if n_obs else None,
                       "valid_months_mean": round(ctx.wsum(a_val, obs_a) / n_obs, 2) if n_obs else None,
                       "observed_pct": round(100 * n_obs / px_total, 2), "months_available": sum(1 for r in monthly if r["month"].startswith(str(year)) and r["status"] in HAVE)})
        annual_categories = annual_category_map(s_acc, th)
        annual_known = annual_categories != CLASS_NODATA
        n_known = ctx.wsum(annual_known.astype(np.uint8), annual_known)
        if not n_known:
            year_rows = [month for month in monthly if month["month"].startswith(f"{year}-")]
            annual[-1]["status_reason"] = missing_data_reason([month["status"] for month in year_rows])
        category_areas = {item["key"]: round(ctx.wsum((annual_categories == item["value"]).astype(np.uint8)), 4)
                          for item in ANNUAL_CATEGORY_ITEMS}
        category_areas["no_data_km2"] = round(ctx.wsum((annual_categories == CLASS_NODATA).astype(np.uint8)), 4)
        annual[-1].update(category_areas)
        annual[-1]["vegetation_seasons_mean"] = round(ctx.wsum(annual_categories, annual_known) / n_known, 2) if n_known else None
        for name, acc in s_acc.items():
            exp = acc["expected"]
            if exp == 0: continue
            valid_months = acc["valid_months"]; vegetation_months = acc["vegetation_months"]
            obs_s = valid_months > 0; n_s = ctx.wsum(obs_s.astype(np.uint8), obs_s)
            row = {"year": year, "season": name, "vegetation_km2": None, "vegetation_share": None, "completeness_pct": 0.0}
            if n_s:
                cls = season_class(acc, th)
                row["vegetation_km2"] = round(ctx.wsum((cls == CLASS_VEG).astype(np.uint8)), 4)
                row["vegetation_share"] = round(ctx.wsum(vegetation_months, obs_s) / ctx.wsum(valid_months, obs_s), 4)
                row["completeness_pct"] = round(100 * ctx.wsum(valid_months) / (exp * px_total), 1)
            else:
                season_months = S.seasons[name]
                season_rows = [month for month in monthly if month["month"].startswith(f"{year}-")
                               and int(month["month"][5:]) in season_months]
                row["status_reason"] = missing_data_reason(
                    [month["status"] for month in season_rows],
                    no_aoi_observations=any(month["status"] in HAVE for month in season_rows),
                )
            seasonal.append(row)
    return {"aoi": {"area_km2": round(ctx.area_km2, 3), "clipped_to_region": ctx.clipped, "pixels": int(ctx.mask.sum())},
            "years": [y0, y1], "monthly": monthly, "seasonal": seasonal, "annual": annual,
            "coverage": {"months_expected": total, "months_with_data": sum(1 for r in monthly if r["status"] in HAVE), "months_not_downloaded": [r["month"] for r in monthly if r["status"] == "not_downloaded"]}}, ctx


def metadata_doc(S, db, store, row, result):
    products = {}
    for product in db.list_cell_products(S.store_hash):
        record = products.setdefault(product["month"], {"scene_ids": set(), "warnings": [], "processed_at": None})
        record["scene_ids"].update(json.loads(product["scene_ids"] or "[]"))
        record["warnings"].extend(json.loads(product["warnings"] or "[]"))
        record["processed_at"] = max(record["processed_at"] or "", product["processed_at"] or "")
    months = []
    for month in result["monthly"]:
        record = products.get(month["month"], {})
        months.append({"month": month["month"], "status": month["status"],
                       "scene_ids": sorted(record.get("scene_ids", ())),
                       "warnings": record.get("warnings", []),
                       "processed_at": record.get("processed_at")})
    return {"analysis": {"id": row["id"], "created": row["created"], "years": result["years"], "aoi": json.loads(row["geometry"]), "aoi_summary": result["aoi"]},
            "software": {"terrapulse": __version__}, "store": {"hash": S.store_hash, "crs": S.grid.crs, "pixel_size": S.grid.pixel_size, "attrs": dict(store.g.attrs)},
            "settings": S.raw, "stored_months": months,
            "definitions": {"vegetation": "Rule-based indicator (see settings.classification), not a validated land-cover class.",
                            "vegetation_km2": "Area of pixels classified as vegetation; projected EPSG:7755 pixel areas are corrected using local projection scale factors.",
                            "observed_pct": "Share of AOI area with at least one valid (cloud-free) observation in that month.",
                            "seasonal_vegetation_km2": "Area classified as vegetation by applying the monthly classification rules to the season's aggregated monthly NDVI metrics.",
                            "vegetation_share": "Mean share of valid months classified as vegetation; descriptive statistic, separate from the seasonal vegetation classification.",
                            "vegetation_months_mean": "Mean number of monthly vegetation classifications per observed pixel.",
                            "vegetation_seasons_mean": "Mean number of seasons classified as vegetation among pixels with at least one known season.",
                            "annual_category_areas": "Area by the number of seasons classified as vegetation. Seasons without valid observations are ignored; pixels with no known season are no-data."}}


# ---------------------------------------------------------------------------------------------- layers
def layer_image(S, store, ctx, layer, statuses, today=None):
    th = S.thresholds(); kind, _, arg = layer.partition(":")
    shp = ctx.mask.shape
    def need(label):
        if statuses.get(label) not in VALID_DATA: raise AnalysisError(f"No data for {label}")
    if kind == "class": need(arg); cls, _, _, _, _ = month_arrays(store, th, arg, ctx); rgba, lg = class_layer(cls, f"Monthly Vegetation")
    #elif kind == "ndvi": need(arg); _, mx, _, _, _ = month_arrays(store, th, arg, ctx); rgba, lg = ndvi_layer(mx, f"Maximum NDVI {arg}")
    elif kind in ("season", "annual"):
        if kind == "season": y, name = arg.split("-"); months = [f"{y}-{m:02d}" for m in S.seasons[name]]
        else: y = arg; months = year_months(int(arg), today)
        if kind == "season":
            acc = season_arrays(store, th, months, statuses, shp, ctx)
            if not acc["valid_months"].any(): raise AnalysisError("No valid data in this period")
            rgba, lg = class_layer(season_class(acc, th), f"Seasonal Vegetation")
        else:
            categories = annual_categories_from_store(S, store, th, y, statuses, shp, ctx, today)
            if not np.any(categories != CLASS_NODATA): raise AnalysisError("No valid data in this period")
            rgba, lg = annual_category_layer(categories, f"Vegetation Intensity")
    else: raise AnalysisError(f"unknown layer '{layer}'")
    rgba[~ctx.mask] = 0; return rgba, lg

def render_layer(S, store, ctx, layer, statuses, today=None):
    rgba, lg = layer_image(S, store, ctx, layer, statuses, today); png, b = to_png_mercator(rgba, ctx.crs, ctx.transform); return png, b, lg

def layer_catalog(S, result, today=None):
    st = {m["month"]: m["status"] for m in result["monthly"]}
    y0, y1 = result["years"]
    months = [m for y in range(y0, y1 + 1) for m in year_months(y, today) if st.get(m) in VALID_DATA]
    years = sorted({int(m[:4]) for m in months}); return {"months": months, "years": years, "seasons": [f"{y}-{s}" for y in years for s in S.seasons]}


# ---------------------------------------------------------------------------------------------- export
def write_tif(path, arr, ctx, nodata, desc):
    prof = dict(driver="GTiff", height=arr.shape[0], width=arr.shape[1], count=1, dtype=arr.dtype, crs=ctx.crs, transform=ctx.transform, nodata=nodata, tiled=True,
                blockxsize=256, blockysize=256, compress="DEFLATE", predictor=3 if arr.dtype.kind == "f" else 2, BIGTIFF="IF_SAFER")
    with rasterio.open(path, "w", **prof) as d:
        d.write(arr, 1); d.set_band_description(1, desc)
        if min(arr.shape) >= 512: d.build_overviews([2, 4, 8], Resampling.nearest if arr.dtype.kind != "f" else Resampling.average)

def csv_text(rows):
    if not rows: return ""
    fieldnames = list(dict.fromkeys(key for row in rows for key in row))
    b = io.StringIO(); w = csv.DictWriter(b, fieldnames=fieldnames); w.writeheader(); w.writerows(rows); return b.getvalue()

def build_export(S, db, store, grid, aid, progress=lambda *a: None, today=None):
    row = db.get_analysis(aid); out = S.analyses_dir / aid; result = json.loads((out / "result.json").read_text())
    ctx = prepare(S, grid, json.loads(row["geometry"])); th = S.thresholds(); y0, y1 = result["years"]
    st = {m["month"]: m["status"] for m in result["monthly"]}
    work = out / "bundle"; shutil.rmtree(work, ignore_errors=True); (work / "rasters").mkdir(parents=True)
    (work / "monthly.csv").write_text(csv_text(result["monthly"])); (work / "seasonal.csv").write_text(csv_text(result["seasonal"])); (work / "annual.csv").write_text(csv_text(result["annual"]))
    (work / "metadata.json").write_text((out / "metadata.json").read_text()); (work / "aoi.geojson").write_text(json.dumps({"type": "Feature", "properties": {"analysis": aid}, "geometry": json.loads(row["geometry"])}))
    jobs = []
    for y in range(y0, y1 + 1): jobs.append(("annual", y)); jobs += [("season", f"{y}-{s}") for s in S.seasons]
    if S.export.include_monthly_rasters: jobs += [("month", m) for y in range(y0, y1 + 1) for m in year_months(y, today) if st.get(m) in VALID_DATA]
    shp = ctx.mask.shape
    for i, (kind, arg) in enumerate(jobs, 1):
        progress(i, len(jobs), f"{kind} {arg}")
        if kind == "month":
            cls, _, _, _, _ = month_arrays(store, th, arg, ctx); cls = np.where(ctx.mask, cls, CLASS_NODATA).astype(np.uint8); write_tif(work / "rasters" / f"vegetation_class_{arg}.tif", cls, ctx, 255, f"0 non-veg, 1 veg, 255 no data ({arg})"); continue
        if kind == "season":
            months = [f"{arg.split('-')[0]}-{m:02d}" for m in S.seasons[arg.split("-")[1]]]
            acc = season_arrays(store, th, months, st, ctx.mask.shape, ctx)
            if not acc["valid_months"].any(): continue
            cls = np.where(ctx.mask, season_class(acc, th), CLASS_NODATA).astype(np.uint8)
            stem = arg.replace("-", "_")
            write_tif(work / "rasters" / f"seasonal_vegetation_class_{stem}.tif", cls, ctx, 255, f"0 non-veg, 1 veg, 255 no data ({arg})")
            share = np.where(ctx.mask & (acc["valid_months"] > 0), acc["vegetation_months"] / np.maximum(acc["valid_months"], 1), np.nan).astype(np.float32)
            write_tif(work / "rasters" / f"seasonal_vegetation_share_{stem}.tif", share, ctx, float("nan"), f"vegetation months / valid months, {arg}")
            continue
        months = year_months(int(arg), today) if kind == "annual" else [f"{arg.split('-')[0]}-{m:02d}" for m in S.seasons[arg.split('-')[1]]]
        veg = np.zeros(shp, np.uint8); val = np.zeros(shp, np.uint8)
        for m in months:
            if st.get(m) in HAVE:
                cls, _, _, _, _ = month_arrays(store, th, m, ctx)
                val += (cls != CLASS_NODATA); veg += (cls == CLASS_VEG)
        if not val.any(): continue
        if kind == "annual":
            categories = annual_categories_from_store(S, store, th, arg, st, shp, ctx, today)
            if not np.any(categories != CLASS_NODATA): continue
            write_tif(work / "rasters" / f"annual_vegetation_seasons_{arg}.tif", np.where(ctx.mask, categories, CLASS_NODATA).astype(np.uint8), ctx, 255,
                      f"0 no season, 1 single, 2 double, 3 triple, 4 all year, 255 no data ({arg})")
            write_tif(work / "rasters" / f"annual_vegetation_months_{arg}.tif", np.where(ctx.mask & (val > 0), veg.astype(np.int16), -1), ctx, -1, f"months with vegetation in {arg} (-1 = never observed)")
            write_tif(work / "rasters" / f"annual_valid_months_{arg}.tif", np.where(ctx.mask, val, 0).astype(np.uint8), ctx, 0, f"months with valid data in {arg}")
    zpath = out / f"terrapulse_{aid}_{y0}-{y1}.zip"; tmp = zpath.with_suffix(".partial")
    with zipfile.ZipFile(tmp, "w") as z:
        for p in sorted(work.rglob("*")):
            if p.is_file(): z.write(p, f"terrapulse_{aid}/{p.relative_to(work).as_posix()}", compress_type=zipfile.ZIP_STORED if p.suffix == ".tif" else zipfile.ZIP_DEFLATED)
    os.replace(tmp, zpath); shutil.rmtree(work, ignore_errors=True); return zpath


# ---------------------------------------------------------------------------------------------- service
class AnalysisService:
    def __init__(self, S, db, grid, store, today=None):
        self.S, self.db, self.grid, self.store, self.today = S, db, grid, store, today
        from .spatial_cache import CellRasterStore
        self.water_store = CellRasterStore(S, db, grid, product="water")
        self.futures = {}

    def submit(self, geometry, y0, y1, product="vegetation"):
        S = self.S
        if product not in ("vegetation", "water"):
            raise AnalysisError("Product must be 'vegetation' or 'water'")
        if y0 > y1: raise AnalysisError("The start year is after the end year")
        first_year = S.water.start_year if product == "water" else S.data_source.start_year
        if y0 < first_year: raise AnalysisError(f"{product.title()} data starts in {first_year}")
        if y1 > (self.today or dt.date.today()).year: raise AnalysisError("The end year is in the future")
        geom, h, bbox = normalize_aoi(geometry); prepare(S, self.grid, geom)                  # validates overlap + size before queueing
        geom = mapping(supported_aoi(S, self.grid, geom))
        h = hash_json(geom); bbox = list(shape(geom).bounds)
        from .spatial_cache import labels_for_years
        labels = labels_for_years(y0, y1, self.today)
        product_store = self.water_store if product == "water" else self.store
        product_store.index_compatible_cache(geom, labels)
        sig = product_store.analysis_signature(geom, labels)
        retry_unavailable = False
        if product == "water" and labels:
            cells = product_store.request_cells(geom)
            cell_ids = sorted({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
            products = self.db.cell_product_versions(
                S.grid.version, cell_ids, labels[0], labels[-1], product_store.product_hash
            )
            covered = {
                (item["cell_id"], item["month"])
                for item in products
                if item["status"] in ("valid", "partial", "all_invalid")
                and int(item["covered_pixels"] or 0) >= int(
                    (S.grid.cell_size_m / S.grid.pixel_size) ** 2
                )
            }
            retry_unavailable = len(covered) < len(cell_ids) * len(labels)
        if product == "water":
            from .water import water_thresholds
            full = hash_json({
                "product": "water",
                "geometry": h,
                "years": [y0, y1],
                "thresholds": water_thresholds(S),
                "seasons": S.seasons,
                "annual_intensity": "season-count-v1",
            })
        else:
            full = hash_json({"g": h, "y": [y0, y1], "c": S.raw["classification"], "s": S.seasons, "n": S.raw["ndvi"], "annual_categories": "season-count-v2"})
        ex = self.db.find_analysis(full, sig)
        if ex and (ex["status"] != "completed" or (
            not retry_unavailable and (S.analyses_dir / ex["id"] / "result.json").exists()
        )):
            return ex["id"], True
        aid = uuid.uuid4().hex[:10]; actual_id = self.db.create_analysis(aid, full, geom, bbox, y0, y1, sig, product)
        self.futures[actual_id] = None
        return actual_id, actual_id != aid

    def _run(self, aid):
        row = self.db.get_analysis(aid); out = self.S.analyses_dir / aid
        def prog(stage, i, n, label):
            if self.db.cancellation_requested(aid): raise JobCancelled("Cancelled from terminal.")
            self.db.update_analysis(aid, stage=stage, progress={"done": i, "total": n, "label": label})
        out.mkdir(parents=True, exist_ok=True)
        from .spatial_cache import labels_for_years
        labels = labels_for_years(row["start_year"], row["end_year"], self.today)
        source_store = self.water_store if row.get("product", "vegetation") == "water" else self.store
        statuses = source_store.ensure_request(json.loads(row["geometry"]), labels, prog)
        row = self.db.get_analysis(aid)
        if row.get("product", "vegetation") == "water":
            from .water import compute_water
            result, ctx = compute_water(self.S, self.grid, source_store, json.loads(row["geometry"]),
                                        row["start_year"], row["end_year"], prog, self.today, statuses)
            products = self.db.list_cell_products(source_store.product_hash)
            months = [item for item in products if item["month"] in {m["month"] for m in result["monthly"]}]
            source_coverage = []
            for item in months:
                group = source_store._open_group(item["cell_id"], item["month"], item["storage_path"])
                attrs = dict(group.attrs) if group is not None else {}
                source_coverage.append({
                    "cell_id": item["cell_id"], "month": item["month"], "status": item["status"],
                    "source_image_ids": json.loads(item["scene_ids"] or "[]"),
                    "source_date_start": attrs.get("source_date_start"),
                    "source_date_end": attrs.get("source_date_end"),
                    "source_image_count": attrs.get("source_image_count", 0),
                    "processed_at": item["processed_at"],
                })
            metadata = {
                "analysis": {"id": row["id"], "created": row["created"],
                             "years": result["years"], "aoi": json.loads(row["geometry"]),
                             "aoi_summary": result["aoi"]},
                "software": {"terrapulse": __version__},
                "store": {"hash": source_store.product_hash, "crs": self.S.grid.crs,
                          "pixel_size": self.S.grid.pixel_size,
                          "grid_version": self.S.grid.version,
                          "attrs": dict(source_store.g.attrs),
                          "monthly_variables": ["water_probability", "water_frequency", "valid_count"],
                          "derived_products_persisted": False},
                "source_coverage": source_coverage,
                "definitions": result["water"],
            }
        else:
            result, ctx = compute(self.S, self.grid, source_store, json.loads(row["geometry"]),
                                  row["start_year"], row["end_year"], prog, self.today, statuses)
            metadata = metadata_doc(self.S, self.db, source_store, row, result)
        (out / "result.json").write_text(json.dumps(result))
        (out / "metadata.json").write_text(json.dumps(metadata, indent=1, default=str))
        self.db.update_analysis(aid, signature=source_store.analysis_signature(json.loads(row["geometry"]), labels))

    def export(self, aid):
        row = self.db.get_analysis(aid)
        if not row or row["status"] != "completed": raise AnalysisError("Run the analysis first")
        if row["export_status"] in ("running", "queued"): return
        self.db.update_analysis(aid, export_status="queued", export_error=None, export_progress={"done": 0, "total": 0, "label": "queued"})
        self.db.enqueue_job(aid + "-x", "export"); self.futures[aid + "-x"] = None

    def run_one(self, worker_id="local-test-worker", job_id=None):
        from .spatial_cache import SpatialCacheError

        job = self.db.claim_job(worker_id, job_id)
        if not job: return False
        aid = job["id"][:-2] if job["kind"] == "export" else job["id"]
        try:
            if job["kind"] == "analysis": self._run(aid)
            elif job["kind"] == "export":
                def export_progress(i, n, label):
                    if self.db.cancellation_requested(job["id"]): raise JobCancelled("Cancelled from terminal.")
                    self.db.update_analysis(aid, export_progress={"done": i, "total": n, "label": label})
                row = self.db.get_analysis(aid)
                if row.get("product", "vegetation") == "water":
                    from .water import build_water_export
                    build_water_export(self.S, self.db, self.water_store, self.grid, aid,
                                       export_progress, self.today)
                else:
                    build_export(self.S, self.db, self.store, self.grid, aid,
                        export_progress, self.today)
            self.db.finish_job(job["id"], True)
        except JobCancelled:
            self.db.finish_job(job["id"], False, "Cancelled from terminal.", retryable=False)
        except AnalysisError as exc:
            self.db.finish_job(job["id"], False, str(exc), retryable=False)
        except SpatialCacheError as exc:
            self.db.finish_job(job["id"], False, str(exc), retryable=False)
        except Exception as exc:
            log.exception("%s job %s failed", job["kind"], job["id"])
            message = f"The {job['kind']} failed unexpectedly (reference {aid}; see the log file)."
            self.db.finish_job(job["id"], False, message, retry_delay=min(300, 2 ** job["attempts"]))
        return True

    def wait(self, key, timeout=120):
        deadline = __import__("time").monotonic() + timeout
        while __import__("time").monotonic() < deadline:
            row = self.db.get_analysis(key[:-2] if key.endswith("-x") else key)
            if key.endswith("-x"):
                if row and row.get("export_status") in ("ready", "failed"): return
            elif row and row["status"] in ("completed", "failed"): return
            if not self.run_one(job_id=key): __import__("time").sleep(.01)
        raise TimeoutError(f"job {key} did not finish within {timeout} seconds")
