from __future__ import annotations
import datetime as dt, json, logging, os, sqlite3, threading, time
from collections import OrderedDict
from pathlib import Path
from fastapi import FastAPI, HTTPException, UploadFile, File, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
import numpy as np
from shapely import transform as transform_geometry
from shapely.geometry import mapping
from shapely.geometry import box as geometry_box
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from . import __version__
from . import aoi_io
from .boundary_tiles import BoundaryTilesNotBuiltError, active_manifest, archive_path
from .climatology import OpenMeteoClimateService, OpenMeteoService, SOIL_MOISTURE_VARIABLES
from .climate_config import OpenMeteoConfig
from .analysis import AnalysisService, AnalysisError, HAVE, prepare, normalize_aoi, render_layer, layer_catalog, supported_aoi
from .cli import setup_logging
from .db import DB
from .dates import last_complete_label, months_between
from .runtime import analysis_runtime
from .settings import Settings, load

log = logging.getLogger("terrapulse.api")
_GEOCODE_LOCK = threading.Lock()
_GEOCODE_CACHE: OrderedDict[str, list[dict]] = OrderedDict()
_GEOCODE_LAST_REQUEST = 0.0


def geocode_places(query: str, bounds: tuple[float, float, float, float]) -> list[dict]:
    global _GEOCODE_LAST_REQUEST
    query = " ".join(query.split())
    normalized = query.casefold()
    with _GEOCODE_LOCK:
        if normalized in _GEOCODE_CACHE:
            _GEOCODE_CACHE.move_to_end(normalized)
            return _GEOCODE_CACHE[normalized]
        wait = 1.0 - (time.monotonic() - _GEOCODE_LAST_REQUEST)
        if wait > 0:
            time.sleep(wait)
        params = urlencode({"q": query, "format": "jsonv2", "limit": 5, "addressdetails": 0})
        request = Request(
            f"https://nominatim.openstreetmap.org/search?{params}",
            headers={"User-Agent": f"TerraPulse/{__version__} (local vegetation analysis application)", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=10) as response:
                raw = json.loads(response.read())
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            log.warning("Geocoding provider request failed: %s", type(exc).__name__)
            raise HTTPException(502, {"code": "geocoder_unavailable", "message": "Location search is temporarily unavailable. Please try again."}) from exc
        finally:
            _GEOCODE_LAST_REQUEST = time.monotonic()

        w, s, e, n = bounds
        results = []
        for item in raw:
            try:
                lat, lon = float(item["lat"]), float(item["lon"])
                name = str(item["display_name"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            results.append({"name": name, "lat": lat, "lon": lon, "inside_region": w <= lon <= e and s <= lat <= n})
        _GEOCODE_CACHE[normalized] = results
        if len(_GEOCODE_CACHE) > 256:
            _GEOCODE_CACHE.popitem(last=False)
        return results

class GeomIn(BaseModel): geometry: dict
class AnalysisIn(BaseModel): geometry: dict; start_year: int; end_year: int; product: str = "vegetation"
class ClimateIn(BaseModel): geometry: dict; start_date: str; end_date: str; selected_month: str | None = None

def err(http_status, code, msg, **extra): raise HTTPException(http_status, {"code": code, "message": msg, **extra})

def create_app(S: Settings | None = None, today: dt.date | None = None) -> FastAPI:
    S = S or load(); S.ensure_dirs(); setup_logging(S)
    env_file = S.root / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key.strip() in ("OPEN_METEO_API_KEY", "OPEN_METEO_API_BASE_URL"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    db = DB(S.db_path)
    grid, store, _ = analysis_runtime(S, db)
    svc = AnalysisService(S, db, grid, store, today)
    climatology = None
    climate_config = S.raw.get("climatology", {})
    try:
        provider_config = OpenMeteoConfig.from_settings(climate_config)
        climate_bounds = S.india_bounds_lonlat
        precipitation = OpenMeteoService(S.db_path, S.data_dir, climate_bounds, provider_config,
            S.limits.max_aoi_km2, model=provider_config.precipitation_model,
            variables=("precipitation_sum",), grid_spacing_degrees=provider_config.precipitation_grid_spacing_degrees)
        temperature = OpenMeteoService(S.db_path, S.data_dir, climate_bounds, provider_config,
            S.limits.max_aoi_km2, model=provider_config.temperature_model,
            variables=("temperature_2m_mean", "temperature_2m_max", "temperature_2m_min",
                       *SOIL_MOISTURE_VARIABLES),
            grid_spacing_degrees=provider_config.temperature_grid_spacing_degrees)
        climatology = OpenMeteoClimateService(precipitation, temperature, seasons=S.seasons)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log.exception("Could not initialize Open-Meteo climatology module: %s", exc)
    app = FastAPI(title="TerraPulse", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(CORSMiddleware, allow_origins=list(S.server.origins), allow_methods=["GET", "POST"], allow_headers=["*"], expose_headers=["X-Bounds", "X-Legend"])
    app.state.S, app.state.db, app.state.svc, app.state.climatology = S, db, svc, climatology

    def need_store():
        if not svc: err(503, "no_data", "The analysis store is unavailable")
    def analysis_or_404(aid):
        r = db.get_analysis(aid)
        if not r: err(404, "not_found", "No such analysis")
        return r

    def store_status():
        cell_products = db.list_cell_products(S.store_hash)
        statuses = {}
        for product in cell_products:
            statuses.setdefault(product["month"], set()).add(product["status"])
        last = last_complete_label(today)
        expected = months_between(f"{S.data_source.start_year}-01", last)
        available_months = [month for month in expected
                            if month in statuses and statuses[month] & set(HAVE + ("no_imagery",))]
        by_year = {}
        for month in expected: by_year.setdefault(int(month[:4]), {"done": 0, "expected": 0})["expected"] += 1
        for month in available_months: by_year[int(month[:4])]["done"] += 1
        jobs = db.list_jobs()
        active = next(({"kind": job["kind"], "done": 0, "total": 0}
                       for job in reversed(jobs) if job["status"] == "running"), None)
        latest_job = jobs[-1] if jobs else None
        processed = max((product["processed_at"] for product in cell_products), default=None)
        failed_months = sorted(month for month, states in statuses.items() if "failed" in states)
        return {"ready": svc is not None, "mode": "sparse",
                "cached_cells": len({r["cell_id"] for r in cell_products}), "cached_cell_months": len(cell_products),
                "problem": None, "months_done": len(available_months), "months_expected": len(expected), "by_year": by_year,
                "years_available": sorted({int(m[:4]) for m in available_months}), "last_processed_at": processed,
                "latest_month": max(available_months, default=None), "active_run": active,
                "last_run": ({"kind": latest_job["kind"], "status": latest_job["status"],
                              "finished": latest_job["updated"]} if latest_job else None),
                "last_update": None, "failed_months": failed_months}

    @app.get("/api/health")
    def health():
        try: db.q("SELECT 1"); ok = True
        except Exception: ok = False
        return {"status": "ok" if ok else "degraded", "version": __version__, "database": ok, "store": svc is not None}

    @app.get("/api/health/gee")
    def gee_healthcheck():
        try:
            from .gee import gee_health
            return gee_health(S)
        except Exception as exc:
            log.warning("GEE health check failed: %s", exc)
            err(503, "gee_unavailable", str(exc))

    @app.get("/api/config")
    def config(): return {**S.public(), "version": __version__, "store": store_status()}

    @app.get("/api/store/status")
    def status(): return store_status()

    @app.get("/api/coverage")
    def vegetation_coverage(
        west: float = Query(ge=-180, le=180),
        south: float = Query(ge=-90, le=90),
        east: float = Query(ge=-180, le=180),
        north: float = Query(ge=-90, le=90),
    ):
        """Return cached 1 km cells for the visible map bounds, colored by available years."""
        if west >= east or south >= north:
            err(422, "invalid_bounds", "Map bounds must have west < east and south < north")
        from pyproj import Transformer
        import math
        bounds = Transformer.from_crs(4326, S.grid.crs, always_xy=True).transform_bounds(
            west, south, east, north, densify_pts=21)
        ox, oy = S.grid.origin_m; size = float(S.grid.cell_size_m)
        min_x = math.floor((bounds[0] - ox) / size); max_x = math.floor((bounds[2] - ox) / size)
        min_y = math.floor((bounds[1] - oy) / size); max_y = math.floor((bounds[3] - oy) / size)
        # Vegetation coverage includes older vegetation source hashes, not water products.
        cached = db.cell_coverage_years(S.grid.version, product="vegetation")
        by_cell = {}
        for row in cached:
            try:
                ix, iy = (int(v) for v in row["cell_id"].removeprefix(S.grid.version + "_").split("_", 1))
            except (ValueError, AttributeError):
                continue
            if min_x <= ix <= max_x and min_y <= iy <= max_y:
                by_cell.setdefault((ix, iy), []).append((int(row["year"]), int(row["months"])))
        inverse = Transformer.from_crs(S.grid.crs, 4326, always_xy=True)
        features = []
        view_span_m = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
        aggregated = len(by_cell) > 4000 or view_span_m > 250_000
        # Pick a block size that remains visible at the current extent, even
        # when only a few isolated cells are cached.
        target_block_m = min(100_000, max(1_000, view_span_m / 100))
        factor = max(1, math.ceil(target_block_m / size)) if aggregated else 1
        bins = by_cell
        if aggregated:
            # At national zoom, replace dense 1 km squares with dynamic bins.
            # Increase the bin width until the response stays lightweight.
            while True:
                bins = {}
                for (ix, iy), entries in by_cell.items():
                    bins.setdefault((math.floor(ix / factor), math.floor(iy / factor)), []).append(entries)
                if len(bins) <= 4000:
                    break
                factor *= 2
        for (ix, iy), entries in bins.items():
            if aggregated:
                cell_entries = entries
                years = sorted({year for cell in cell_entries for year, _ in cell})
                year_count = round(sum(len(cell) for cell in cell_entries) / len(cell_entries))
                months = sum(count for cell in cell_entries for _, count in cell)
                covered_cells = len(cell_entries)
                total_cells = factor * factor
                x0, y0 = ox + ix * factor * size, oy + iy * factor * size
                width = factor * size
                cell_id = f"aggregate_{factor}km_{ix}_{iy}"
            else:
                years = sorted(year for year, _ in entries)
                year_count = len(years)
                months = sum(count for _, count in entries)
                covered_cells = total_cells = 1
                x0, y0 = ox + ix * size, oy + iy * size
                width = size
                cell_id = f"{S.grid.version}_{ix}_{iy}"
            polygon = geometry_box(x0, y0, x0 + width, y0 + width)
            polygon = transform_geometry(polygon, lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))
            features.append({"type": "Feature", "geometry": mapping(polygon), "properties": {
                "cell_id": cell_id, "year_count": year_count, "years": years,
                "months": months, "aggregated": aggregated,
                "covered_cells": covered_cells, "total_cells": total_cells,
                "coverage_pct": round(covered_cells / total_cells * 100, 2),
            }})
        years = sorted({year for feature in features for year in feature["properties"]["years"]})
        message = (f"Showing the share of cached cells at this zoom level." if aggregated else
                   None if features else "No cached vegetation data in this map view yet.")
        return {"type": "FeatureCollection", "features": features, "years": years, "message": message,
                "aggregated": aggregated, "resolution_km": factor if aggregated else 1}

    @app.get("/api/datasets")
    def datasets():
        collection = S.data_source.gee_collection
        display_name = ("Sentinel-2 L2A" if collection == "COPERNICUS/S2_SR_HARMONIZED"
                        else collection.replace("-", " ").replace("_", " ").title())
        def acquired_at(value):
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed
        acquired = db.q("SELECT acquired FROM scene_log")
        latest = max((acquired_at(row["acquired"]) for row in acquired), default=None)
        water_products = db.list_cell_products(svc.water_store.product_hash) if svc else []
        latest_water_month = max(
            (row["month"] for row in water_products if row["status"] in HAVE and (row["valid_pixels"] or 0) > 0),
            default=None,
        )
        climate_status = climatology.status() if climatology else {}
        return {"datasets": [{
            "id": collection,
            "name": display_name,
            "latest_data": latest.date().isoformat() if latest else None,
        }, {
            "id": "GOOGLE/DYNAMICWORLD/V1",
            "name": "Dynamic World V1 water metrics",
            "latest_data": f"{latest_water_month}-01" if latest_water_month else None,
        }, {
            "id": "open-meteo-era5-precipitation",
            "name": "ERA5 precipitation (Open-Meteo)",
            "latest_data": climate_status.get("sources", {}).get("precipitation", {}).get("available_through"),
        }, {
            "id": "open-meteo-era5-land-temperature",
            "name": "ERA5-Land temperature (Open-Meteo)",
            "latest_data": climate_status.get("sources", {}).get("temperature", {}).get("available_through"),
        }, {
            "id": "open-meteo-era5-land-soil-moisture",
            "name": "ERA5-Land soil moisture (Open-Meteo)",
            "latest_data": climate_status.get("sources", {}).get("soil_moisture", {}).get("available_through"),
        }]}

    @app.get("/api/climatology/status")
    def climatology_status():
        if climatology is None:
            err(503, "climatology_unavailable", "Open-Meteo climatology could not be initialized")
        status = climatology.status()
        return status

    @app.post("/api/climatology/open-meteo")
    @app.post("/api/climatology/rainfall")
    def climate_analysis(body: ClimateIn):
        if climatology is None:
            err(503, "climatology_unavailable", "Open-Meteo climatology could not be initialized")
        try:
            return climatology.query(body.geometry, body.start_date, body.end_date, body.selected_month)
        except ValueError as exc:
            err(422, "invalid_climate_request", str(exc))
        except sqlite3.Error as exc:
            log.exception("Open-Meteo AOI query failed: %s", exc)
            err(503, "climate_query_failed", "Could not query Open-Meteo data")
        except Exception as exc:
            log.exception("Open-Meteo AOI processing failed: %s", exc)
            err(503, "climate_processing_failed", "Could not retrieve or process Open-Meteo climate data. Check backend logs and API access.")

    @app.get("/api/geocode")
    def geocode(q: str = Query(min_length=2, max_length=120)):
        query = " ".join(q.split())
        if len(query) < 2:
            err(422, "invalid_query", "Enter at least 2 characters to search")
        return {"results": geocode_places(query, S.india_bounds_lonlat)}

    @app.get("/api/boundaries/tiles/manifest")
    def boundary_tiles_manifest(response: Response):
        try:
            manifest = active_manifest(S.data_dir)
        except BoundaryTilesNotBuiltError:
            err(404, "boundary_tiles_not_built", "Optimized administrative boundary tiles have not been generated.")
        except FileNotFoundError as exc:
            log.error("Administrative boundary archive unavailable: %s", exc)
            err(503, "boundary_tiles_unavailable", "The active administrative boundary archive is missing or unavailable.")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            log.error("Administrative boundary manifest unavailable: %s", exc)
            err(503, "boundary_tiles_unavailable", "The administrative boundary manifest is invalid or unavailable.")
        response.headers["Cache-Control"] = "no-cache"
        return manifest

    @app.get("/api/boundaries/tiles/{version}.pmtiles")
    def boundary_tiles_archive(version: str):
        try:
            path = archive_path(S.data_dir, version)
        except FileNotFoundError:
            err(404, "boundary_tiles_not_found", "No administrative boundary archive exists for this version.")
        return FileResponse(path, media_type="application/vnd.pmtiles",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # ---------------------------------------------------------------- AOI
    @app.post("/api/aoi/validate")
    def aoi_validate(body: GeomIn):
        try:
            geom, h, bbox = normalize_aoi(body.geometry); ctx = prepare(S, grid, geom)
        except AnalysisError as e: err(422, "invalid_aoi", str(e))
        return {"valid": True, "geometry": geom, "bbox": bbox, "area_km2": round(ctx.area_km2, 2), "clipped_to_region": ctx.clipped}

    @app.post("/api/aoi/upload")
    async def aoi_upload(file: UploadFile = File(...)):
        limit = int(S.limits.max_upload_mb * 1_000_000); data = await file.read(limit + 1)
        if len(data) > limit: err(413, "file_too_large", f"Upload limit is {S.limits.max_upload_mb} MB")
        name = (file.filename or "").lower()
        try:
            if name.endswith((".geojson", ".json")): g = aoi_io.from_geojson_bytes(data)
            elif name.endswith(".kml"): g = aoi_io.from_kml_bytes(data)
            elif name.endswith(".zip"): g = aoi_io.from_shapefile_zip(data)
            else: err(415, "unsupported_file", "Supported: .geojson/.json, .kml, .zip (shapefile)")
        except aoi_io.AOIError as e: err(422, "invalid_aoi", str(e))
        return aoi_validate(GeomIn(geometry=mapping(g)))

    # ---------------------------------------------------------------- analyses
    def submit_analysis(body: AnalysisIn, product: str):
        need_store()
        try: aid, reused = svc.submit(body.geometry, body.start_year, body.end_year, product)
        except AnalysisError as e: err(422, "invalid_request", str(e))
        return {"id": aid, "reused": reused}

    @app.post("/api/analyses", status_code=202)
    def create_analysis(body: AnalysisIn):
        return submit_analysis(body, body.product)

    @app.post("/api/water/analyses", status_code=202)
    def create_water_analysis(body: AnalysisIn):
        return submit_analysis(body, "water")

    @app.post("/api/water/cache")
    def water_cache_availability(body: AnalysisIn):
        need_store()
        if body.start_year < S.water.start_year or body.end_year > (today or dt.date.today()).year:
            err(422, "invalid_request", "Water cache request years are outside supported dates")
        if body.start_year > body.end_year:
            err(422, "invalid_request", "The start year is after the end year")
        from .spatial_cache import SpatialCacheError
        try:
            geometry, _, _ = normalize_aoi(body.geometry)
            prepare(S, grid, geometry)
            geometry = mapping(supported_aoi(S, grid, geometry))
            from .spatial_cache import labels_for_years
            labels = labels_for_years(body.start_year, body.end_year, today)
            cells = svc.water_store.request_cells(geometry)
            cell_ids = sorted({grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
            products = db.cell_product_versions(
                S.grid.version, cell_ids, labels[0], labels[-1], svc.water_store.product_hash
            ) if labels else []
        except (AnalysisError, ValueError, SpatialCacheError) as exc:
            err(422, "invalid_request", str(exc))
        indexed = {(item["cell_id"], item["month"]): item for item in products}
        total = len(cell_ids) * len(labels)
        missing = []
        unavailable = []
        for cell_id in cell_ids:
            for month in labels:
                item = indexed.get((cell_id, month))
                complete = bool(
                    item
                    and int(item["covered_pixels"] or 0) >= int((S.grid.cell_size_m / S.grid.pixel_size) ** 2)
                    and item["status"] in ("valid", "partial", "all_invalid")
                )
                if not complete:
                    missing.append({"cell_id": cell_id, "month": month})
                    if item and item["status"] == "no_imagery":
                        unavailable.append({"cell_id": cell_id, "month": month})
        return {
            "grid_version": S.grid.version,
            "source_collection": "GOOGLE/DYNAMICWORLD/V1",
            "source_processing_version": "dynamic_world_monthly_metrics_v1",
            "requested_months": labels,
            "requested_cells": len(cell_ids),
            "requested_cell_months": total,
            "complete_cell_months": total - len(missing),
            "missing_cell_months": missing,
            "unavailable_cell_months": unavailable,
        }

    @app.post("/api/jobs/cancel-all")
    def cancel_all_jobs():
        """Cancel queued work and request cancellation for running jobs."""
        return db.cancel_all_jobs()

    def public(r):
        out = {k: r[k] for k in ("id", "status", "stage", "error", "start_year", "end_year", "created", "finished", "product")}
        out["progress"] = json.loads(r["progress"]) if r["progress"] else None
        out["export"] = {"status": r["export_status"], "progress": json.loads(r["export_progress"]) if r["export_progress"] else None, "error": r["export_error"]}
        out["aoi"] = json.loads(r["geometry"]); out["bbox"] = json.loads(r["bbox"]); return out

    @app.get("/api/analyses")
    def analyses(limit: int = 20): return [public(r) for r in db.q("SELECT * FROM analyses ORDER BY rowid DESC LIMIT ?", (min(limit, 100),))]

    @app.get("/api/analyses/{aid}")
    def analysis(aid: str):
        r = analysis_or_404(aid); out = public(r)
        f = S.analyses_dir / aid / "result.json"
        if r["status"] == "completed" and f.exists(): out["result"] = json.loads(f.read_text())
        return out

    def ctx_of(r): return prepare(S, grid, json.loads(r["geometry"]))

    @app.get("/api/analyses/{aid}/layers")
    def layers(aid: str):
        need_store(); r = analysis_or_404(aid)
        result_path = S.analyses_dir / aid / "result.json"
        if not result_path.exists(): err(409, "not_ready", "The analysis results are not ready")
        result = json.loads(result_path.read_text())
        if r.get("product", "vegetation") == "water":
            from .water import water_layer_catalog
            return water_layer_catalog(result)
        return layer_catalog(S, result, today)

    @app.get("/api/analyses/{aid}/preview")
    def preview(aid: str, layer: str):
        need_store(); r = analysis_or_404(aid)
        result_path = S.analyses_dir / aid / "result.json"
        if not result_path.exists(): err(409, "not_ready", "The analysis results are not ready")
        statuses = {month["month"]: month["status"] for month in json.loads(result_path.read_text())["monthly"]}
        try:
            if r.get("product", "vegetation") == "water":
                from .water import water_layer_image
                png, b, lg = water_layer_image(S, svc.water_store, ctx_of(r), layer, statuses)
            else:
                png, b, lg = render_layer(S, store, ctx_of(r), layer, statuses, today)
        except (AnalysisError, KeyError, ValueError) as e: err(404, "layer_not_found", str(e))
        return Response(png, media_type="image/png", headers={"X-Bounds": json.dumps(b), "X-Legend": json.dumps(lg), "Cache-Control": "private, max-age=120"})

    @app.post("/api/analyses/{aid}/export", status_code=202)
    def start_export(aid: str):
        need_store(); analysis_or_404(aid)
        try: svc.export(aid)
        except AnalysisError as e: err(409, "not_ready", str(e))
        return {"started": True}

    @app.get("/api/analyses/{aid}/download/{what}")
    def download(aid: str, what: str):
        r = analysis_or_404(aid); d = S.analyses_dir / aid
        if what == "zip":
            zs = sorted(d.glob("terrapulse_*.zip"))
            if r["export_status"] != "ready" or not zs: err(409, "not_ready", "The ZIP has not been prepared yet")
            return FileResponse(zs[-1], filename=zs[-1].name, media_type="application/zip")
        if what == "monthly.csv":
            f = d / "result.json"
            if not f.exists(): err(409, "not_ready", "No results yet")
            from .analysis import csv_text
            return Response(csv_text(json.loads(f.read_text())["monthly"]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="terrapulse_{aid}_monthly.csv"'})
        err(404, "unknown_download", what)

    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if S.server.serve_frontend and (dist / "index.html").is_file():
        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            f = (dist / path).resolve()
            if path and dist.resolve() in f.parents and f.is_file(): return FileResponse(f)
            if path.startswith("api/"): raise HTTPException(404, {"code": "not_found", "message": "No such endpoint"})
            return FileResponse(dist / "index.html")
    return app

def app_factory(): return create_app()
