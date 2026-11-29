import io, json, zipfile, pytest, shapefile
import numpy as np
from shapely import transform as transform_geometry
from shapely.geometry import mapping, box, shape
from pyproj import CRS, Transformer
from terrapulse import aoi_io
from terrapulse.aoi_io import AOIError

AOI = mapping(box(74.2, 23.8, 74.22, 23.82))
GJ = json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": AOI}]}).encode()
KML = b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><Polygon><outerBoundaryIs><LinearRing><coordinates>74.2,23.8,0 74.22,23.8,0 74.22,23.82,0 74.2,23.82,0 74.2,23.8,0</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Document></kml>'

def test_manual_benchmark_aoi_preserves_center_and_projected_area():
    result = aoi_io.manual_benchmark_aoi(26.4931, 75.5736, 10.0)
    forward = Transformer.from_crs(4326, result["projected_crs"], always_xy=True)
    polygon = transform_geometry(shape(result["geometry"]),
                                 lambda coords: np.column_stack(forward.transform(coords[:, 0], coords[:, 1])))
    center_x, center_y = forward.transform(75.5736, 26.4931)
    assert result["projected_crs"] == "EPSG:32643"
    assert polygon.area / 1_000_000 == pytest.approx(10.0, abs=1e-8)
    assert polygon.centroid.x == pytest.approx(center_x, abs=1e-6)
    assert polygon.centroid.y == pytest.approx(center_y, abs=1e-6)

@pytest.mark.parametrize("lat,lon,area,crs", [
    (85, 75, 10, "AUTO_UTM"), (26, 181, 10, "AUTO_UTM"),
    (26, 75, 0, "AUTO_UTM"), (float("nan"), 75, 10, "AUTO_UTM"),
    (26, 75, 10, "EPSG:4326"), (0, 180, 10, "AUTO_UTM"),
])
def test_manual_benchmark_aoi_rejects_invalid_configuration(lat, lon, area, crs):
    with pytest.raises(AOIError):
        aoi_io.manual_benchmark_aoi(lat, lon, area, crs)

def shp_zip(drop=None, prj=True, utm=False):
    buf = {k: io.BytesIO() for k in ("shp", "shx", "dbf")}; w = shapefile.Writer(**buf); w.field("n", "N")
    ring = [(74.2, 23.8), (74.22, 23.8), (74.22, 23.82), (74.2, 23.82), (74.2, 23.8)]
    if utm: t = Transformer.from_crs(4326, 32643, always_xy=True); ring = [t.transform(x, y) for x, y in ring]
    w.poly([ring[::-1]]); w.record(1); w.close(); z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        for k, v in buf.items():
            if k != drop: zf.writestr(f"a.{k}", v.getvalue())
        if prj: zf.writestr("a.prj", CRS.from_epsg(32643 if utm else 4326).to_wkt())
    return z.getvalue()

def test_all_formats_give_same_bounds():
    for g in (aoi_io.from_geojson_bytes(GJ), aoi_io.from_kml_bytes(KML), aoi_io.from_shapefile_zip(shp_zip()), aoi_io.from_shapefile_zip(shp_zip(utm=True))):
        b = g.bounds; assert b == pytest.approx((74.2, 23.8, 74.22, 23.82), abs=1e-4)

@pytest.mark.parametrize("fn,data,msg", [
    (aoi_io.from_geojson_bytes, b"{not json", "JSON"), (aoi_io.from_geojson_bytes, b'{"type":"Point","coordinates":[1,2]}', "No polygon"),
    (aoi_io.from_kml_bytes, b"<kml", "KML"), (aoi_io.from_shapefile_zip, b"nozip", "zip")])
def test_bad_inputs(fn, data, msg):
    with pytest.raises(AOIError, match=msg): fn(data)

def test_shapefile_problems():
    with pytest.raises(AOIError, match=r"\.dbf"): aoi_io.from_shapefile_zip(shp_zip(drop="dbf"))
    with pytest.raises(AOIError, match="prj"): aoi_io.from_shapefile_zip(shp_zip(prj=False, utm=True))
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf: zf.writestr("../evil.shp", b"x")
    with pytest.raises(AOIError, match="unsafe"): aoi_io.from_shapefile_zip(z.getvalue())

def test_self_intersecting_polygon_rejected():
    bow = json.dumps({"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}).encode()
    with pytest.raises(AOIError, match="invalid"): aoi_io.from_geojson_bytes(bow)
