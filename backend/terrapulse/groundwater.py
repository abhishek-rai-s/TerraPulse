"""India-WRIS groundwater observations cached in TerraPulse's SQLite database."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pyogrio
from pyproj import CRS, Transformer
import rasterio
from PIL import Image
from shapely import transform as shapely_transform
from shapely.geometry import Point, shape
from .terrain_source import Gem15Catalog, TerrainCellStore, GEM15_VERTICAL_DATUM

API_URL = "https://indiawris.gov.in/Dataset/Ground%20Water%20Level"
AGENCIES = {
    "andhra pradesh": ["APWRIMS", "Andhra Pradesh GW"], "bihar": ["Bihar GW"],
    "chhattisgarh": ["Chhattisgarh GW"], "delhi": ["Delhi SW GW"], "goa": ["Goa"],
    "gujarat": ["Gujarat SW GW"], "haryana": ["Haryana GW", "Irrigation & Water Resources Department, Haryana"],
    "himachal pradesh": ["Himachal Pradesh"], "jharkhand": ["Jharkhand GW"], "karnataka": ["Karnataka GW"],
    "kerala": ["Kerala Ground Water"], "madhya pradesh": ["Madhya Pradesh GW"], "maharashtra": ["Maharashtra GW"],
    "manipur": ["Manipur"], "meghalaya": ["Meghalaya"], "mizoram": ["Mizoram"], "nagaland": ["Nagaland"],
    "odisha": ["Odisha GW"], "puducherry": ["Puducherry"], "punjab": ["Punjab GW"], "rajasthan": ["Rajasthan GW"],
    "tamil nadu": ["Tamil Nadu SW GW"], "telangana": ["Telangana GW"], "tripura": ["Tripura"],
    "uttar pradesh": ["UPGW"], "uttarakhand": ["Uttarakhand"], "west bengal": ["DWRID, Govt. of West Bengal"],
}


def load_wris_mappings(mapping_path):
    try:
        with open(mapping_path, encoding="utf-8-sig") as source:
            mapping = json.load(source)
    except FileNotFoundError:
        mapping = {"state_aliases": {}, "district_aliases": []}
    if not isinstance(mapping, dict) or not isinstance(mapping.get("state_aliases"), dict) or not isinstance(mapping.get("district_aliases"), list):
        raise ValueError("WRIS mapping must contain state_aliases object and district_aliases list")
    state_aliases = {}
    for key, value in mapping["state_aliases"].items():
        boundary_name, api_name = str(key).strip(), str(value).strip()
        if not boundary_name or not api_name:
            raise ValueError("WRIS state aliases need non-empty boundary and API names")
        state_aliases[boundary_name.casefold()] = api_name
    district_aliases = {}
    for item in mapping["district_aliases"]:
        if not isinstance(item, dict) or not all(key in item for key in ("boundary_state", "boundary_district", "api_districts")):
            raise ValueError("Each WRIS district mapping needs boundary_state, boundary_district, and api_districts")
        names = item["api_districts"]
        if not isinstance(names, list) or not names or any(not str(name).strip() for name in names):
            raise ValueError("api_districts mappings must be non-empty lists of names")
        key = (str(item["boundary_state"]).strip().casefold(), str(item["boundary_district"]).strip().casefold())
        if key in district_aliases:
            raise ValueError(f"Duplicate WRIS district mapping: {key[0]} / {key[1]}")
        district_aliases[key] = [str(name).strip() for name in names]
    return state_aliases, district_aliases


def _idw_value(x, y, station_x, station_y, values):
    distances = np.hypot(np.asarray(station_x) - x, np.asarray(station_y) - y)
    within10 = np.flatnonzero(distances <= 10000)
    within5 = within10[distances[within10] <= 5000]
    selected = within5 if len(within5) >= 3 else within10
    if not len(selected):
        return None
    chosen_distances = distances[selected]
    exact = np.flatnonzero(chosen_distances < 1e-6)
    station_values = np.asarray(values)
    if len(exact):
        return float(station_values[selected[exact[0]]])
    return float(np.average(station_values[selected], weights=1 / np.maximum(chosen_distances, 1.0) ** 2))


def _depth_surface(dem, groundwater_elevation):
    dem = np.asarray(dem, dtype=np.float32)
    groundwater_elevation = np.asarray(groundwater_elevation, dtype=np.float32)
    if dem.shape != groundwater_elevation.shape:
        raise ValueError("DEM and groundwater elevation grids must have the same shape")
    valid = np.isfinite(dem) & np.isfinite(groundwater_elevation)
    return np.where(valid, dem - groundwater_elevation, np.nan).astype(np.float32)


class GroundwaterService:
    def __init__(self, db_path, boundary_path, mapping_path, data_dir, grid):
        self.db_path, self.boundary_path = str(db_path), str(boundary_path)
        self.mapping_path = str(mapping_path)
        self.terrain_cells, self.grid = TerrainCellStore(data_dir, grid), grid
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS groundwater_stations (
                station_id TEXT PRIMARY KEY, station_code TEXT NOT NULL, station_name TEXT,
                agency TEXT, state TEXT, district TEXT, latitude REAL, longitude REAL,
                dem_elevation_m REAL, elevation_status TEXT NOT NULL DEFAULT 'not_sampled', station_status TEXT NOT NULL DEFAULT 'active', exclusion_reason TEXT);
              CREATE TABLE IF NOT EXISTS groundwater_monthly (
                station_id TEXT NOT NULL, month TEXT NOT NULL, groundwater_mbgl REAL, groundwater_elevation_m REAL,
                valid_observation_count INTEGER NOT NULL, qc_status TEXT NOT NULL,
                confidence TEXT NOT NULL, datatype_code TEXT NOT NULL,
                PRIMARY KEY(station_id,month), FOREIGN KEY(station_id) REFERENCES groundwater_stations(station_id));
              CREATE TABLE IF NOT EXISTS groundwater_coverage (
                state TEXT NOT NULL,district TEXT NOT NULL,agency TEXT NOT NULL,start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,status TEXT NOT NULL,updated_at TEXT NOT NULL,
                PRIMARY KEY(state,district,agency,start_date,end_date));
              CREATE TABLE IF NOT EXISTS groundwater_qc_profiles (
                station_id TEXT PRIMARY KEY, sample_count INTEGER NOT NULL, mean_value REAL, std_value REAL,
                lower_3sigma REAL, upper_3sigma REAL, profile_basis TEXT NOT NULL, updated_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS groundwater_qc_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, station_id TEXT NOT NULL, event_start TEXT,
                event_end TEXT, rule TEXT NOT NULL, category TEXT NOT NULL, affected_count INTEGER NOT NULL,
                value REAL, action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(groundwater_stations)")}
            for name, kind in (("dem_source", "TEXT"), ("dem_resolution_m", "REAL"), ("dem_vertical_datum", "TEXT"),
                               ("dem_sample_method", "TEXT"), ("dem_sampled_at", "TEXT")):
                if name not in columns:
                    db.execute(f"ALTER TABLE groundwater_stations ADD COLUMN {name} {kind}")
            monthly_columns = {row[1] for row in db.execute("PRAGMA table_info(groundwater_monthly)")}
            if "groundwater_elevation_m" not in monthly_columns:
                db.execute("ALTER TABLE groundwater_monthly ADD COLUMN groundwater_elevation_m REAL")
            station_columns = {row[1] for row in db.execute("PRAGMA table_info(groundwater_stations)")}
            for name, kind in (("station_status", "TEXT NOT NULL DEFAULT 'active'"), ("exclusion_reason", "TEXT")):
                if name not in station_columns:
                    db.execute(f"ALTER TABLE groundwater_stations ADD COLUMN {name} {kind}")

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _districts(self, geom):
        aoi = shape(geom)
        lon, lat = aoi.centroid.x, aoi.centroid.y
        local = CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs")
        project = Transformer.from_crs("EPSG:4326", local, always_xy=True).transform
        center = Point(*project(lon, lat))
        frame = pyogrio.read_dataframe(self.boundary_path, columns=["state_name", "district"],
                                       bbox=(lon-.2, lat-.2, lon+.2, lat+.2))
        frame["geometry"] = frame.geometry.map(lambda geometry: shapely_transform(
            geometry, lambda coordinates: np.column_stack(project(coordinates[:,0],coordinates[:,1]))
        ))
        boundary_units = sorted({(str(row["state_name"]).strip(), str(row["district"]).strip())
                                 for _, row in frame.iterrows() if row.geometry.distance(center) <= 10000})
        state_aliases, district_aliases = load_wris_mappings(self.mapping_path)
        api_units = []
        for state, district in boundary_units:
            api_state = state_aliases.get(state.casefold(), state)
            api_districts = district_aliases.get((state.casefold(), district.casefold()), [district])
            api_units.extend((api_state, api_district, state, district) for api_district in api_districts)
        return sorted(set(api_units))

    @staticmethod
    def _api_rows(state, district, agency, start, end):
        page = 0
        while True:
            query = urlencode({"stateName": state, "districtName": district, "agencyName": agency,
                               "startdate": start, "enddate": end, "download": "true", "page": page, "size": 1000})
            request = Request(f"{API_URL}?{query}", data=b"", headers={"accept": "application/json"}, method="POST")
            with urlopen(request, timeout=90) as response:
                batch = json.loads(response.read())
            if not isinstance(batch, list) or not batch:
                return
            yield from batch
            if len(batch) < 1000:
                return
            page += 1

    def refresh(self, geometry, start_year, end_year):
        districts = self._districts(geometry)
        start = f"{start_year}-01-01"
        last_complete_day = dt.date.today().replace(day=1) - dt.timedelta(days=1)
        end_day = min(last_complete_day, dt.date(end_year, 12, 31))
        end = end_day.isoformat()
        processed = 0
        failures = 0
        with self.connect() as db:
            for state, district, boundary_state, boundary_district in districts:
                for agency in ["CGWB", *AGENCIES.get(boundary_state.casefold(), [])]:
                    covered = db.execute("SELECT status FROM groundwater_coverage WHERE state=? AND district=? AND agency=? AND start_date=? AND end_date=?",
                                         (state, district, agency, start, end)).fetchone()
                    if covered and covered[0] == "complete":
                        continue
                    try:
                        batch = list(self._api_rows(state, district, agency, start, end))
                        station_readings = defaultdict(list)
                        for row in batch:
                            code = str(row.get("datatypeCode", "")).strip().upper()
                            if code not in ("HGZ", "GGZ"):
                                continue
                            try:
                                signed = float(row.get("dataValue"))
                                lat, lon = float(row.get("latitude")), float(row.get("longitude"))
                                well_depth = float(row.get("wellDepth")) if row.get("wellDepth") is not None else None
                                stamp = row.get("dataTime")
                                if isinstance(stamp, dict):
                                    date = dt.date(int(stamp["year"]), int(stamp.get("monthValue", 1)), int(stamp.get("dayOfMonth", 1)))
                                else:
                                    date = dt.date.fromisoformat(str(stamp)[:10])
                            except (TypeError, ValueError, KeyError):
                                continue
                            station_code = str(row.get("stationCode") or "").strip()
                            if not station_code:
                                continue
                            station_id = hashlib.sha1(f"{agency.strip().casefold()}|{station_code}".encode("utf-8")).hexdigest()[:20]
                            db.execute("""INSERT INTO groundwater_stations(station_id,station_code,station_name,agency,state,district,latitude,longitude)
                              VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(station_id) DO UPDATE SET station_name=excluded.station_name,
                              agency=excluded.agency,state=excluded.state,district=excluded.district,latitude=excluded.latitude,longitude=excluded.longitude""",
                              (station_id, station_code, row.get("stationName"), agency, state, district, lat, lon))
                            # Preserve datatype convention; contradictory signs are excluded.
                            valid_sign = (code == "GGZ" and signed < 0) or (code == "HGZ" and signed > 0)
                            if not math.isfinite(signed) or not valid_sign or signed == -999:
                                if math.isfinite(signed) and signed != -999 and not valid_sign:
                                    db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                      (station_id,str(date),str(date),"DATATYPE_SIGN_MISMATCH","sign_convention_mismatch",1,signed,"excluded","GGZ must be negative before conversion; HGZ must be positive.",dt.datetime.now(dt.timezone.utc).isoformat()))
                                continue
                            if not (6 <= lat <= 38 and 67 <= lon <= 98):
                                continue
                            value = -signed if code == "GGZ" else signed
                            station_readings[station_id].append((date, value, code, well_depth))
                            processed += 1
                        invalid = defaultdict(set)
                        for station_id, readings in station_readings.items():
                            readings.sort(key=lambda record: record[0])
                            values = np.asarray([record[1] for record in readings], dtype=float)
                            finite_depths = [record[3] for record in readings if record[3] is not None and math.isfinite(record[3])]
                            if finite_depths and math.isclose(float(np.median(finite_depths)), 1.0, abs_tol=1e-6):
                                invalid[station_id].update(range(len(readings)))
                                db.execute("UPDATE groundwater_stations SET station_status='excluded',exclusion_reason='wellDepth=1 project rule' WHERE station_id=?", (station_id,))
                                db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                                           (station_id,str(readings[0][0]),str(readings[-1][0]),"WELL_DEPTH_1","station_exclusion",len(readings),"excluded","Project-specific wellDepth=1 rule",dt.datetime.now(dt.timezone.utc).isoformat()))
                                continue
                            db.execute("UPDATE groundwater_stations SET station_status='active',exclusion_reason=NULL WHERE station_id=?", (station_id,))
                            mean = float(values.mean())
                            std = float(values.std(ddof=1)) if len(values) > 1 else 0.0
                            if len(values) >= 10:
                                lower, upper = mean-3*std, mean+3*std
                                db.execute("INSERT OR REPLACE INTO groundwater_qc_profiles VALUES(?,?,?,?,?,?,?,?)",
                                           (station_id,len(values),mean,std,lower,upper,"station historical observations",dt.datetime.now(dt.timezone.utc).isoformat()))
                                for index, value in enumerate(values):
                                    if value < lower or value > upper:
                                        invalid[station_id].add(index)
                                        db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                                   (station_id,str(readings[index][0]),str(readings[index][0]),"THREE_SIGMA","statistical_outlier",1,float(value),"excluded","Outside station-specific historical mean ± 3 standard deviations",dt.datetime.now(dt.timezone.utc).isoformat()))
                            run_value, run_start = None, 0
                            for index, value in enumerate(values):
                                run_start = run_start if run_value is not None and math.isclose(float(value), run_value, abs_tol=1e-9) else index
                                if run_value is not None and math.isclose(float(value), run_value, abs_tol=1e-9):
                                    if index-run_start+1 == 8:
                                        db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                                   (station_id,str(readings[run_start][0]),str(readings[index][0]),"REPEATED_VALUE_RUN","plateau_review",8,float(value),"flagged","Repeated readings are flagged for review and retained",dt.datetime.now(dt.timezone.utc).isoformat()))
                                else:
                                    run_value = float(value)
                            scale = max(float(np.std(values)),1e-9)
                            for index in range(1,len(values)-1):
                                before,current,after=values[index-1:index+2]
                                if abs(current-before)>3*scale and abs(after-current)>3*scale and abs(after-before)<=scale:
                                    invalid[station_id].add(index)
                                    db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                               (station_id,str(readings[index][0]),str(readings[index][0]),"JUMP_REVERSAL","sudden_jump_reversal",1,float(current),"excluded","Isolated spike followed by immediate reversal",dt.datetime.now(dt.timezone.utc).isoformat()))
                        filtered = defaultdict(list)
                        for station_id, readings in station_readings.items():
                            for index, (date, value, code, _) in enumerate(readings):
                                if index not in invalid[station_id]:
                                    filtered[(station_id,date.strftime("%Y-%m"))].append((value,code))
                                else:
                                    filtered.setdefault((station_id,date.strftime("%Y-%m")), [])
                        for station_id, readings in station_readings.items():
                            for month in {date.strftime("%Y-%m") for date, *_ in readings}:
                                db.execute("DELETE FROM groundwater_monthly WHERE station_id=? AND month=?", (station_id,month))
                        for (station_id, month), values in filtered.items():
                            if not values:
                                continue
                            mean = float(np.mean([value for value, _ in values]))
                            codes = ",".join(sorted({code for _, code in values}))
                            confidence = "low" if len(values)==1 else "moderate"
                            db.execute("""INSERT INTO groundwater_monthly(station_id,month,groundwater_mbgl,valid_observation_count,qc_status,confidence,datatype_code)
                              VALUES(?,?,?,?,?,?,?) ON CONFLICT(station_id,month) DO UPDATE SET groundwater_mbgl=excluded.groundwater_mbgl,
                              valid_observation_count=excluded.valid_observation_count,qc_status=excluded.qc_status,confidence=excluded.confidence,datatype_code=excluded.datatype_code""",
                              (station_id, month, mean, len(values), "qc_approved", confidence, codes))
                        db.execute("INSERT OR REPLACE INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                                   (state,district,agency,start,end,"complete",dt.datetime.now(dt.timezone.utc).isoformat()))
                    except Exception as exc:
                        failures += 1
                        db.execute("INSERT OR REPLACE INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                                   (state,district,agency,start,end,"failed: "+str(exc)[:400],dt.datetime.now(dt.timezone.utc).isoformat()))
        return {"districts": len(districts), "observations_updated": processed, "failed_requests": failures}

    def sample_dem(self, geometry=None):
        with self.connect() as db:
            stations = [dict(row) for row in db.execute("SELECT * FROM groundwater_stations WHERE dem_elevation_m IS NULL")]
        if geometry is not None:
            centroid = shape(geometry).centroid
            local = CRS.from_proj4(f"+proj=aeqd +lat_0={centroid.y} +lon_0={centroid.x} +datum=WGS84 +units=m +no_defs")
            project = Transformer.from_crs("EPSG:4326", local, always_xy=True)
            x0,y0=project.transform(centroid.x,centroid.y)
            near=[]
            for station in stations:
                x,y=project.transform(station["longitude"],station["latitude"])
                if math.hypot(x-x0,y-y0)<=10000:
                    near.append(station)
            stations=near
        if not stations:
            return {"sampled": 0, "missing": 0}
        west, east = min(s["longitude"] for s in stations), max(s["longitude"] for s in stations)
        south, north = min(s["latitude"] for s in stations), max(s["latitude"] for s in stations)
        bounds = (max(67.0, west - .01), max(6.0, south - .01), min(98.0, east + .01), min(38.0, north + .01))
        try:
            items = Gem15Catalog().items_for_bounds(bounds)
        except Exception:
            items = []
        sampled = missing = 0
        for station in stations:
            item = next((candidate for candidate in items if candidate.bounds[0] <= station["longitude"] <= candidate.bounds[2]
                         and candidate.bounds[1] <= station["latitude"] <= candidate.bounds[3]), None)
            try:
                if item is None:
                    raise ValueError("outside GEM-15 coverage")
                x, y = Transformer.from_crs("EPSG:4326", item.crs, always_xy=True).transform(station["longitude"], station["latitude"])
                row, col = rasterio.transform.rowcol(item.transform, x, y)
                gx, gy = Transformer.from_crs("EPSG:4326", self.grid.crs, always_xy=True).transform(station["longitude"], station["latitude"])
                ix, iy = self.grid.cell_indices(gx, gy)
                cell = self.terrain_cells.read_cell(item, self.grid.cell_id(ix, iy))
                local_row, local_col = rasterio.transform.rowcol(cell.transform, x, y)
                r0, r1 = max(0, local_row-1), min(cell.values.shape[0], local_row+2)
                c0, c1 = max(0, local_col-1), min(cell.values.shape[1], local_col+2)
                neighborhood = np.ma.asarray(cell.values[r0:r1, c0:c1]).compressed()
                neighborhood = neighborhood[np.isfinite(neighborhood)]
                elevation = float(np.median(neighborhood)) if neighborhood.size else None
                if elevation is None:
                    raise ValueError("GEM-15 NoData at station")
                status = "valid"
            except Exception:
                elevation, status = None, "unavailable"
            with self.connect() as db:
                db.execute("""UPDATE groundwater_stations SET dem_elevation_m=?,elevation_status=?,dem_source=?,
                  dem_resolution_m=?,dem_vertical_datum=?,dem_sample_method=?,dem_sampled_at=? WHERE station_id=?""",
                  (elevation,status,"GEM-15 v1 DTM",15.0,GEM15_VERTICAL_DATUM,"3x3 pixel median",
                   dt.datetime.now(dt.timezone.utc).isoformat(),station["station_id"]))
                if elevation is not None:
                    db.execute("UPDATE groundwater_monthly SET groundwater_elevation_m=?-groundwater_mbgl WHERE station_id=?",
                               (elevation,station["station_id"]))
            sampled += elevation is not None
            missing += elevation is None
        return {"sampled": sampled, "missing": missing}

    def result(self, geometry, start_year=None, end_year=None):
        aoi = shape(geometry).centroid
        lat0, lon0 = aoi.y, aoi.x
        lat_pad = 10 / 111.32
        lon_pad = min(180.0, 10 / max(111.32 * math.cos(math.radians(lat0)), 1e-6))
        rows = self.connect()
        try:
            query = """SELECT s.*,m.month,m.groundwater_mbgl,m.groundwater_elevation_m,
                m.valid_observation_count,m.qc_status,m.confidence
                FROM groundwater_stations s JOIN groundwater_monthly m USING(station_id)
                WHERE s.latitude BETWEEN ? AND ? AND s.longitude BETWEEN ? AND ?"""
            params = (lat0 - lat_pad, lat0 + lat_pad, lon0 - lon_pad, lon0 + lon_pad)
            if start_year is not None and end_year is not None:
                query += " AND m.month BETWEEN ? AND ?"
                params += (f"{start_year}-01", f"{end_year}-12")
            query += " ORDER BY m.month,s.station_code"
            data = [dict(r) for r in rows.execute(query, params)]
        finally:
            rows.close()
        for r in data:
            lat, lon = math.radians(r["latitude"]), math.radians(r["longitude"])
            a, b = math.radians(lat0), math.radians(lon0)
            r["distance_km"] = 6371 * 2 * math.asin(math.sqrt(math.sin((lat-a)/2)**2 + math.cos(a)*math.cos(lat)*math.sin((lon-b)/2)**2))
        data = [row for row in data if row["distance_km"] <= 10]
        annual_station_values = []
        for station_id in {r["station_id"] for r in data if r["distance_km"] <= 10}:
            station_rows = [r for r in data if r["station_id"] == station_id and r["distance_km"] <= 10]
            for year in sorted({int(r["month"][:4]) for r in station_rows}):
                year_rows = [r for r in station_rows if int(r["month"][:4]) == year]
                depths = [r["groundwater_mbgl"] for r in year_rows if r["groundwater_mbgl"] is not None and r["qc_status"] == "qc_approved"]
                elevations = [r["groundwater_elevation_m"] for r in year_rows if r["groundwater_elevation_m"] is not None and r["qc_status"] == "qc_approved"]
                if len(depths) >= 9 or len(elevations) >= 9:
                    first = year_rows[0]
                    annual_station_values.append({"station_id":station_id,"station_code":first["station_code"],
                      "station_name":first["station_name"],"agency":first["agency"],"latitude":first["latitude"],
                      "longitude":first["longitude"],"year":year,
                      "groundwater_mbgl":float(np.mean(depths)) if len(depths)>=9 else None,
                      "groundwater_elevation_m":float(np.mean(elevations)) if len(elevations)>=9 else None,
                      "valid_depth_months":len(depths),"valid_elevation_months":len(elevations),
                      "dem_elevation_m":first["dem_elevation_m"],"dem_vertical_datum":first["dem_vertical_datum"]})
        monthly = []
        for month in sorted({r["month"] for r in data}):
            candidates = [r for r in data if r["month"] == month and r["distance_km"] <= 10]
            primary = [r for r in candidates if r["distance_km"] <= 5]
            chosen = primary if len(primary) >= 3 else candidates
            elevation_candidates = [r for r in candidates if r["groundwater_elevation_m"] is not None]
            primary_elevations = [r for r in elevation_candidates if r["distance_km"] <= 5]
            chosen_elevations = primary_elevations if len(primary_elevations) >= 3 else elevation_candidates
            for r in chosen:
                r["selection_radius_km"] = 5 if len(primary) >= 3 else 10
            value = None
            if chosen:
                distances = np.array([r["distance_km"] for r in chosen], dtype=float)
                values = np.array([r["groundwater_mbgl"] for r in chosen], dtype=float)
                exact = np.where(distances < 1e-6)[0]
                value = float(values[exact[0]]) if len(exact) else float(np.average(values, weights=1/np.maximum(distances, .001)**2))
            elevation_rows = chosen_elevations
            elevation = None
            if elevation_rows:
                distances = np.array([r["distance_km"] for r in elevation_rows], dtype=float)
                values = np.array([r["groundwater_elevation_m"] for r in elevation_rows], dtype=float)
                exact = np.where(distances < 1e-6)[0]
                elevation = float(values[exact[0]]) if len(exact) else float(np.average(values, weights=1/np.maximum(distances, .001)**2))
            monthly.append({"month": month, "groundwater_mbgl_idw": value, "groundwater_elevation_idw": elevation,
                            "stations_used": len(chosen), "stations_used_elevation":len(chosen_elevations),
                            "selection_radius_km": 5 if len(primary) >= 3 else 10 if chosen else None,
                            "elevation_selection_radius_km":5 if len(primary_elevations)>=3 else 10 if chosen_elevations else None,
                            "confidence": "No Data" if not chosen else "Low" if len(chosen)==1 else "Moderate" if len(chosen)<3 else "High"})
        return {"monthly": monthly, "stations": data, "annual_station_values": annual_station_values,
                "aoi_reference": {"latitude":lat0,"longitude":lon0},
                "source": {"name":"India-WRIS Ground Water Level", "url":API_URL,
                           "method":"HGZ retained; GGZ sign converted; datatype-specific contradictory signs excluded."}}

    def annual_map(self, geometry, year, unit):
        """Render annual IDW groundwater surface, deriving m bgl from cached GEM-15 DTM."""
        if unit not in ("mbgl", "amsl"):
            raise ValueError("Groundwater map unit must be mbgl or amsl")
        from .terrain import assemble_dtm, build_processing_grid

        aoi = shape(geometry)
        centroid = aoi.centroid
        with self.connect() as db:
            latest = db.execute("SELECT MAX(updated_at) FROM groundwater_coverage").fetchone()[0] or "no-coverage"
        cache_key = hashlib.sha256(json.dumps({"version":"annual_idw_v1", "centroid":[round(centroid.x,6),round(centroid.y,6)],
          "year":int(year),"unit":unit,"coverage":latest},sort_keys=True).encode()).hexdigest()
        cache_dir = Path(self.terrain_cells.root).parent.parent / "groundwater" / "maps"
        cache_dir.mkdir(parents=True, exist_ok=True)
        png_path, metadata_path = cache_dir / f"{cache_key}.png", cache_dir / f"{cache_key}.json"
        if png_path.exists() and metadata_path.exists():
            return png_path.read_bytes(), json.loads(metadata_path.read_text(encoding="utf-8"))

        annual_data = self.result(geometry, year, year)["annual_station_values"]
        stations = [row for row in annual_data if row["year"] == int(year) and row["groundwater_elevation_m"] is not None]
        if not stations:
            raise ValueError(f"No stations have at least 9 valid monthly groundwater elevation values in {year}")

        local_crs = CRS.from_proj4(f"+proj=aeqd +lat_0={centroid.y} +lon_0={centroid.x} +datum=WGS84 +units=m +no_defs")
        to_local = Transformer.from_crs("EPSG:4326", local_crs, always_xy=True)
        to_wgs84 = Transformer.from_crs(local_crs, "EPSG:4326", always_xy=True)
        local_circle = Point(0, 0).buffer(10000, quad_segs=48)
        circle = shapely_transform(local_circle, lambda coordinates: np.column_stack(
            to_wgs84.transform(coordinates[:,0],coordinates[:,1])
        ))
        surface_grid = build_processing_grid(circle, resolution=250, context_m=0)
        height, width = surface_grid.aoi_mask.shape
        x = surface_grid.transform.c + (np.arange(width, dtype=float) + .5) * surface_grid.transform.a
        y = surface_grid.transform.f + (np.arange(height, dtype=float) + .5) * surface_grid.transform.e
        xx, yy = np.meshgrid(x, y)
        to_local_grid = Transformer.from_crs(surface_grid.crs, local_crs, always_xy=True)
        local_x, local_y = to_local_grid.transform(xx, yy)
        station_x, station_y = to_local.transform([row["longitude"] for row in stations], [row["latitude"] for row in stations])
        elevation_values = np.asarray([row["groundwater_elevation_m"] for row in stations], dtype=np.float32)
        surface = np.full((height,width), np.nan, dtype=np.float32)
        for row_index in range(height):
            for col_index in range(width):
                if not surface_grid.aoi_mask[row_index,col_index]:
                    continue
                value = _idw_value(local_x[row_index,col_index],local_y[row_index,col_index],station_x,station_y,elevation_values)
                if value is not None:
                    surface[row_index,col_index] = value

        projected_bounds = (surface_grid.transform.c,
          surface_grid.transform.f + surface_grid.transform.e * surface_grid.height,
          surface_grid.transform.c + surface_grid.transform.a * surface_grid.width,
          surface_grid.transform.f)
        dem_valid = np.ones((height,width), dtype=bool)
        if unit == "mbgl":
            grid_transformer = Transformer.from_crs(surface_grid.crs, self.grid.crs, always_xy=True)
            national_bounds = grid_transformer.transform_bounds(*projected_bounds, densify_pts=21)
            origin_x, origin_y = map(float,self.grid.origin_m)
            cell_size = float(self.grid.cell_size_m)
            x0,x1=math.floor((national_bounds[0]-origin_x)/cell_size),math.floor((national_bounds[2]-origin_x)/cell_size)
            y0,y1=math.floor((national_bounds[1]-origin_y)/cell_size),math.floor((national_bounds[3]-origin_y)/cell_size)
            cells=[self.grid.cell_id(ix,iy) for iy in range(y0,y1+1) for ix in range(x0,x1+1)]
            geographic_bounds = Transformer.from_crs(surface_grid.crs,4326,always_xy=True).transform_bounds(*projected_bounds,densify_pts=21)
            items = Gem15Catalog().items_for_bounds(geographic_bounds)
            cell_to_geo = Transformer.from_crs(self.grid.crs,4326,always_xy=True)
            windows=[]
            for cell_id in cells:
                _, ix_text, iy_text = cell_id.rsplit("_",2)
                ix,iy=int(ix_text),int(iy_text)
                left,bottom=origin_x+ix*cell_size,origin_y+iy*cell_size
                geo=cell_to_geo.transform_bounds(left,bottom,left+cell_size,bottom+cell_size,densify_pts=21)
                for item in items:
                    if item.bounds[0] <= geo[2] and item.bounds[2] >= geo[0] and item.bounds[1] <= geo[3] and item.bounds[3] >= geo[1]:
                        windows.append(self.terrain_cells.read_cell(item,cell_id))
            if not windows:
                raise ValueError("The existing GEM-15 cache has no DTM coverage for the annual groundwater map")
            dem, dem_valid = assemble_dtm(windows,surface_grid)
        else:
            dem = np.zeros((height,width),dtype=np.float32)
        valid = np.isfinite(surface) & surface_grid.aoi_mask
        raster = surface if unit == "amsl" else _depth_surface(dem,surface)
        valid &= np.isfinite(raster) & (dem_valid if unit == "mbgl" else True)
        raster = np.where(valid,raster,np.nan)
        if not valid.any():
            raise ValueError("No groundwater surface is supported by valid stations and DEM coverage")
        minimum,maximum=float(np.nanmin(raster)),float(np.nanmax(raster))
        palette=[(0.0,(43,131,186)),(.25,(171,221,164)),(.5,(255,255,191)),(.75,(253,174,97)),(1.0,(215,25,28))]
        norm=np.zeros(raster.shape,dtype=np.float32) if maximum==minimum else np.clip((raster-minimum)/(maximum-minimum),0,1)
        rgba=np.zeros((*raster.shape,4),dtype=np.uint8)
        for channel in range(3):
            rgba[...,channel]=np.interp(norm,[p[0] for p in palette],[p[1][channel] for p in palette]).astype(np.uint8)
        rgba[...,3]=np.where(valid,190,0).astype(np.uint8)
        output=io.BytesIO(); Image.fromarray(rgba,"RGBA").save(output,"PNG",optimize=True); png=output.getvalue()
        bounds_geo=Transformer.from_crs(surface_grid.crs,4326,always_xy=True).transform_bounds(*projected_bounds,densify_pts=21)
        legend={"title":f"Annual groundwater {'depth' if unit=='mbgl' else 'elevation'} · {year}","type":"ramp",
          "min":minimum,"max":maximum,"unit":"m bgl" if unit=="mbgl" else "m EGM96",
          "stops":[[v,f"#{r:02x}{g:02x}{b:02x}"] for v,(r,g,b) in palette],
          "note":f"IDW power 2 from annual station means (≥9 valid months); 5 km primary / 10 km fallback. {'Depth is GEM-15 DTM minus interpolated groundwater elevation.' if unit=='mbgl' else 'GEM-15 EGM96 vertical reference.'} Outside station support and DEM coverage is transparent."}
        bounds=[[bounds_geo[1],bounds_geo[0]],[bounds_geo[3],bounds_geo[2]]]
        metadata={"bounds":bounds,"legend":legend}
        png_path.write_bytes(png); metadata_path.write_text(json.dumps(metadata),encoding="utf-8")
        return png,metadata
