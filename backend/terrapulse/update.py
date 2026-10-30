"""Scheduled/manual update: fetch months not yet stored plus a re-check window of recent months (new scenes get published days late).
   python -m terrapulse.update"""
from .cli import context, fail
from .settings import SettingsError, load
from .store import StoreMismatch
from .fetch import plan_months

def main(argv=None):
    try: S = load()
    except SettingsError as e: fail(str(e))
    if S.cache.mode == "sparse":
        fail("cache.mode='sparse' updates only requested cell-month coverage; scheduled whole-region update is disabled.")
    try: S, db, grid, store, fetcher = context(create=False)
    except StoreMismatch as e: fail(str(e))
    except Exception as e:
        if "does not exist" in str(e): fail("No data store yet. Run scripts\\bootstrap.ps1 first.")
        raise
    months = plan_months(S, db, "update")
    if not months: print("Nothing to do."); raise SystemExit(0)
    r = fetcher.run(months, "update")
    print(f"Update finished: {r['processed']} month(s) added/changed, {r['skipped']} unchanged, {r['no_imagery']} without imagery, {r['failed']} failed.")
    raise SystemExit(0 if r["status"] in ("completed",) else 1)

if __name__ == "__main__": main()
