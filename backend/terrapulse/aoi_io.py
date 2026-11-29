"""AOI parsing/validation. All inputs end as WGS84 Polygon/MultiPolygon GeoJSON geometry."""
from __future__ import annotations
import io, json, math, zipfile, xml.etree.ElementTree as ET
from shapely.geometry import shape, mapping, Polygon
from shapely.ops import unary_union
from pyproj import CRS, Transformer
import shapely

class AOIError(ValueError): pass
ALLOWED_ZIP = {".shp", ".shx", ".dbf", ".prj", ".cpg"}

def manual_benchmark_aoi(center_lat, center_lon, area_km2, crs="AUTO_UTM"):
    """Construct the explicitly configured square in its local UTM CRS."""
    values = (center_lat, center_lon, area_km2)
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
               for value in values):
        raise AOIError("Benchmark coordinates and area must be finite numbers")
    if not -80 <= center_lat <= 84:
        raise AOIError("AUTO_UTM supports latitudes between -80 and 84 degrees")
    if not -180 <= center_lon <= 180:
        raise AOIError("Benchmark longitude must be between -180 and 180 degrees")
    if area_km2 <= 0:
        raise AOIError("Benchmark area must be greater than zero")
    if crs != "AUTO_UTM":
        raise AOIError("Benchmark CRS must be AUTO_UTM")
    zone = min(60, int((center_lon + 180) / 6) + 1)
    projected_crs = CRS.from_epsg((32600 if center_lat >= 0 else 32700) + zone)
    forward = Transformer.from_crs(4326, projected_crs, always_xy=True)
    inverse = Transformer.from_crs(projected_crs, 4326, always_xy=True)
    x, y = forward.transform(center_lon, center_lat)
    half_side = math.sqrt(area_km2 * 1_000_000) / 2
    projected_corners = [(x + dx, y + dy) for dx, dy in (
        (-half_side, -half_side), (half_side, -half_side),
        (half_side, half_side), (-half_side, half_side),
    )]
    projected_polygon = Polygon(projected_corners)
    corners = [inverse.transform(*point) for point in projected_corners]
    if any(abs(corners[index][0] - corners[(index + 1) % len(corners)][0]) > 180
           for index in range(len(corners))):
        raise AOIError("Benchmark AOI crosses the antimeridian")
    polygon = _validate(Polygon(corners))
    return {
        "geometry": mapping(polygon),
        "center_lat": center_lat,
        "center_lon": center_lon,
        "configured_area_km2": area_km2,
        "projected_area_km2": projected_polygon.area / 1_000_000,
        "projected_crs": projected_crs.to_string(),
    }

def from_geojson_bytes(b: bytes):
    try: o = json.loads(b)
    except Exception: raise AOIError("File is not valid JSON/GeoJSON")
    geoms = []
    def walk(x):
        t = x.get("type")
        if t == "FeatureCollection": [walk(f) for f in x.get("features", [])]
        elif t == "Feature": walk(x.get("geometry") or {})
        elif t in ("Polygon", "MultiPolygon"): geoms.append(shape(x))
        elif t == "GeometryCollection": [walk(g) for g in x.get("geometries", [])]
    walk(o)
    if o.get("crs") and "4326" not in json.dumps(o["crs"]) and "CRS84" not in json.dumps(o["crs"]):
        raise AOIError("GeoJSON must be in WGS84 (EPSG:4326)")
    return _union(geoms)

def from_kml_bytes(b: bytes):
    try: root = ET.fromstring(b)
    except ET.ParseError: raise AOIError("File is not valid KML")
    ln = lambda e: e.tag.rsplit("}", 1)[-1]
    def child(el, name): return next((c for c in el if ln(c) == name), None)
    def ring(el):
        co = next((e for e in el.iter() if ln(e) == "coordinates"), None)
        if co is None: raise AOIError("KML polygon has no coordinates")
        txt = (co.text or "").split()
        pts = [tuple(float(v) for v in t.split(",")[:2]) for t in txt]
        return pts
    geoms = []
    for pm in (e for e in root.iter() if ln(e) == "Polygon"):
        ob = child(pm, "outerBoundaryIs")
        if ob is None: continue
        holes = [ring(h) for h in pm if ln(h) == "innerBoundaryIs"]
        geoms.append(Polygon(ring(ob), holes))
    return _union(geoms)

def from_shapefile_zip(b: bytes, max_unzipped=20_000_000):
    import shapefile
    try: z = zipfile.ZipFile(io.BytesIO(b))
    except zipfile.BadZipFile: raise AOIError("Not a valid zip file")
    files = {}
    total = 0
    for i in z.infolist():
        name = i.filename
        if name.startswith("/") or ".." in name.replace("\\", "/").split("/") or "\\" in name.split("/")[0] and ".." in name:
            raise AOIError("Zip contains unsafe paths")
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in ALLOWED_ZIP:
            total += i.file_size
            if total > max_unzipped: raise AOIError("Zip too large when extracted")
            files[ext] = z.read(i)
    missing = [e for e in (".shp", ".shx", ".dbf") if e not in files]
    if missing: raise AOIError(f"Shapefile zip is missing required component(s): {', '.join(missing)}")
    try: r = shapefile.Reader(shp=io.BytesIO(files[".shp"]), shx=io.BytesIO(files[".shx"]), dbf=io.BytesIO(files[".dbf"]))
    except Exception: raise AOIError("Shapefile could not be read (corrupt?)")
    geoms = [shape(s.__geo_interface__) for s in r.shapes() if s.shapeType in (5, 15, 25, 3 + 2)]
    geoms = [g for g in geoms if g.geom_type in ("Polygon", "MultiPolygon")]
    g = _union(geoms, validate=False)
    if ".prj" in files:
        try: crs = CRS.from_wkt(files[".prj"].decode("utf8", "ignore"))
        except Exception: raise AOIError("Could not interpret .prj coordinate system")
        if crs != CRS.from_epsg(4326):
            t = Transformer.from_crs(crs, 4326, always_xy=True)
            import numpy as np
            g = shapely.transform(g, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))
    else:
        b_ = g.bounds
        if not (-180 <= b_[0] and b_[2] <= 180 and -90 <= b_[1] and b_[3] <= 90):
            raise AOIError("Shapefile has no .prj and coordinates are not lon/lat; add the .prj file")
    return _validate(g)

def _union(geoms, validate=True):
    if not geoms: raise AOIError("No polygon geometry found in the file")
    g = unary_union(geoms)
    return _validate(g) if validate else g

def _validate(g):
    if g.is_empty: raise AOIError("Geometry is empty")
    if not g.is_valid:
        raise AOIError("Polygon is invalid (self-intersecting or malformed). Redraw or repair it.")
    if g.geom_type not in ("Polygon", "MultiPolygon"): raise AOIError("AOI must be a polygon")
    w, s, e, n = g.bounds
    if not (-180 <= w and e <= 180 and -90 <= s and n <= 90): raise AOIError("Coordinates outside lon/lat range; is this WGS84?")
    return g

def admin_boundaries(path):
    """Optional admin boundary list from a user-supplied GeoJSON (TERRAPULSE_BOUNDARIES). Not bundled."""
    if not path: return {}
    fc = json.load(open(path, encoding="utf8"))
    return {str(f["properties"].get("name") or i): f["geometry"] for i, f in enumerate(fc["features"])}
