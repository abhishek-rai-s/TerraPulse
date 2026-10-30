"""python -m terrapulse.inspect_cli -- what is downloaded, how big, what ran last."""
from .settings import load
from .db import DB
def size(p):
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0
def main():
    S = load(); db = DB(S.db_path); print(f"data dir : {S.data_dir}\nstore hash: {S.store_hash}   crs {S.grid.crs}   pixel {S.grid.pixel_size}   cloud<={S.data_source.max_cloud_percent}%")
    for d in ("database", "store", "analyses", "logs"): print(f"  {d:9s} {size(S.data_dir / d) / 1e6:10.1f} MB")
    months = db.list_months(); by = {}
    for m in months: by.setdefault(m["month"][:4], {}).setdefault(m["status"], 0); by[m["month"][:4]][m["status"]] += 1
    print("\nmonths stored per year (status counts):")
    for y, c in sorted(by.items()): print(f"  {y}: {c}")
    print("\nlast runs:")
    for r in db.q("SELECT kind,status,started,finished,summary FROM runs ORDER BY id DESC LIMIT 6"): print(f"  {r['started'][:19]}  {r['kind']:9s} {r['status']:24s} {r['summary'] or ''}")
    print(f"\nanalyses: {db.q('SELECT COUNT(*) n FROM analyses')[0]['n']}   failed months: {[m['month'] for m in months if m['status']=='failed'] or 'none'}")
if __name__ == "__main__": main()
