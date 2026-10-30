"""Smoke tests.
  python -m terrapulse.smoke           offline: SYNTHETIC scenes -> store -> analysis -> ZIP, in a temp folder
  python -m terrapulse.smoke --real    REAL: downloads one month for a 2 km box at the centre of your region from the STAC catalogue
                                       (temp folder; does not touch your main data).  Options: --month YYYY-MM  --size-km 2"""
import argparse, datetime as dt, sys, tempfile, time, zipfile
from pathlib import Path
from shapely.geometry import box, mapping

def _run(S, scenes, month, label):
    from .cli import context
    from .fetch import last_complete_label
    from .analysis import AnalysisService
    from .store import RegionStore
    t0 = time.time(); lines = []
    S, db, grid, store, f = context(S, emit=lambda l: (lines.append(l), print("  ", l)), **({"discover_fn": scenes} if scenes else {}))
    r = f.run([month], "bootstrap"); m = db.get_month(month)
    print(f"[{label}] month {month}: {m['status'] if m else 'none'}  scenes={m['n_scenes'] if m else 0}  coverage={m['valid_fraction'] if m else None}")
    if not m or m["status"] not in ("valid", "partial"): print("  no usable data for this month" + ("" if scenes else " (cloudy, unpublished, or catalogue assets differ from the assumed layout - see log)")); return False
    svc = AnalysisService(S, db, grid, store); aid, _ = svc.submit(mapping(box(*S.bounds_lonlat)), int(month[:4]), int(month[:4])); svc.wait(aid)
    a = db.get_analysis(aid); print(f"[{label}] analysis: {a['status']} {a['error'] or ''}")
    if a["status"] != "completed": return False
    svc.export(aid); svc.wait(aid + "-x"); a = db.get_analysis(aid); zs = list((S.analyses_dir / aid).glob("*.zip"))
    print(f"[{label}] zip: {a['export_status']}  {zs[0].name if zs else ''}  {len(zipfile.ZipFile(zs[0]).namelist()) if zs else 0} files  total {time.time()-t0:.0f}s")
    return a["export_status"] == "ready"

def synthetic():
    import datetime as dt
    from .settings import load
    from .synthetic import make_scene
    tmp = Path(tempfile.mkdtemp(prefix="terrapulse_smoke_")); S = load(overrides={"paths": {"data_dir": str(tmp / "data")}, "region": {"size_km": 2}, "grid": {"pixel_size": 10}, "data_source": {"start_year": 2020}}).ensure_dirs()
    sc = [make_scene(tmp, f"s{i}", S, r, n, 4, dt.date(2020, 5, 1 + 5 * i)) for i, (r, n) in enumerate([(5000, 6000), (2000, 8000), (2500, 7500)])]
    def disc(bbox, a, b): return [s for s in sc if a <= s.datetime.date() <= b], []
    print(f"[synthetic] SYNTHETIC data in {tmp}"); return _run(S, disc, "2020-05", "synthetic")

def real(a):
    from .settings import load
    base = load(); lon, lat = base.region.center_lonlat if not base.raw["region"].get("bounds_lonlat") else (sum(base.bounds_lonlat[0::2]) / 2, sum(base.bounds_lonlat[1::2]) / 2)
    t = dt.date.today().replace(day=1) - dt.timedelta(days=45); month = a.month or t.strftime("%Y-%m"); tmp = Path(tempfile.mkdtemp(prefix="terrapulse_real_smoke_"))
    S = load(overrides={"paths": {"data_dir": str(tmp / "data")}, "region": {"center_lonlat": [lon, lat], "size_km": a.size_km, "bounds_lonlat": None}, "data_source": {"start_year": int(month[:4])}}).ensure_dirs()
    print(f"[real] {a.size_km} km box at {lon:.4f}E {lat:.4f}N, month {month}, source {S.data_source.stac_url}  (temp folder {tmp})"); return _run(S, None, month, "real")

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--real", action="store_true"); ap.add_argument("--month"); ap.add_argument("--size-km", type=float, default=2.0); a = ap.parse_args()
    ok = real(a) if a.real else synthetic(); print("PASS" if ok else "FAIL"); sys.exit(0 if ok else 1)
if __name__ == "__main__": main()
