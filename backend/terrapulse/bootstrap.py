"""FIRST-TIME download of the whole region.   python -m terrapulse.bootstrap [--years 2022-2024] [--force] [--rebuild --yes]
Resumable: months already stored are skipped. Ctrl+C is safe."""
import argparse, shutil
from .cli import context, fail
from .settings import load, SettingsError
from .store import StoreMismatch
from .fetch import plan_months
from .db import DB

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("--years", help="e.g. 2022-2024 (default: start_year .. now)")
    ap.add_argument("--force", action="store_true", help="re-download months even if stored"); ap.add_argument("--rebuild", action="store_true", help="DELETE the store and start over (needed after changing [STORE] settings)")
    ap.add_argument("--yes", action="store_true"); a = ap.parse_args(argv)
    try: S = load()
    except SettingsError as e: fail(str(e))
    if S.cache.mode == "sparse":
        fail("cache.mode='sparse' fills only requested India cells through analysis jobs; whole-region bootstrap is disabled. Use scripts\\start-backend.ps1 and submit an AOI.")
    if a.rebuild:
        if not a.yes: fail("--rebuild deletes all downloaded data. Add --yes to confirm.")
        shutil.rmtree(S.data_dir / "store", ignore_errors=True)
        with DB(S.db_path).tx() as c: c.execute("DELETE FROM store_months")
        print("Store deleted.")
    years = None
    if a.years:
        try: y0, _, y1 = a.years.partition("-"); years = (int(y0), int(y1 or y0))
        except ValueError: fail("--years must look like 2022 or 2022-2024")
    try: S, db, grid, store, fetcher = context(S)
    except StoreMismatch as e: fail(str(e))
    months = plan_months(S, db, "bootstrap", years, force=a.force)
    if not months: fail("no months to process for that range")
    done = {m["month"] for m in db.list_months() if m["status"] != "failed"}
    todo = months if a.force else [m for m in months if m not in done]
    raw_gb = grid.width * grid.height * 6 * len(months) / 1e9
    print(f"Region {S.region.size_km} km, grid {grid.width}x{grid.height} ({grid.crs}, pixel {grid.pixel_size}), {len(months)} months in range, {len(months)-len(todo)} already stored")
    print(f"Estimated store size for this range: ~{raw_gb:.1f} GB raw, roughly {raw_gb/2:.0f}-{raw_gb:.0f} GB compressed. Data folder: {S.data_dir}")
    print("Downloads read only the pixels inside the region. Expect hours for the full history; Ctrl+C is safe, rerun to resume.\n")
    r = fetcher.run(months, "bootstrap", force=a.force)
    raise SystemExit(0 if r["status"] in ("completed", "completed_with_failures") else 1)

if __name__ == "__main__": main()
