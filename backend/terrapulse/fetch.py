"""Downloads/processes months into the regional store, with live progress. Used by bootstrap (first time) and update (scheduled)."""
from __future__ import annotations
import datetime as dt, json, logging, time
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
from .core import MonthAccumulator, NODATA_I16
from .ingest import read_day, discover
from .store import months_between, label_index

log = logging.getLogger("terrapulse.fetch")

def hms(sec):
    sec = int(max(0, sec)); return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"

def month_bounds(label):
    y, m = int(label[:4]), int(label[5:]); nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return dt.date(y, m, 1), nxt - dt.timedelta(days=1)

def current_label(today=None):
    t = today or dt.date.today(); return f"{t.year:04d}-{t.month:02d}"

def last_complete_label(today=None):
    t = today or dt.date.today(); first = t.replace(day=1); p = first - dt.timedelta(days=1); return f"{p.year:04d}-{p.month:02d}"

def make_discover(S):
    d = S.data_source
    if d.provider == "gee":
        from .gee import discover_gee
        return lambda bbox, start, end: discover_gee(S, bbox, start, end)
    def fn(bbox, start, end):
        return discover(bbox, start, end, max_cloud=d.max_cloud_percent, stac_url=d.stac_url, collection=d.collection, assets=(d.asset_red, d.asset_nir, d.asset_scl))
    return fn


class Fetcher:
    def __init__(self, S, db, store, grid, discover_fn=None, emit=None, read_day_fn=read_day, today=None):
        if S.data_source.provider == "gee":
            raise ValueError("The GEE monthly-product provider uses sparse CellRasterStore jobs, not dense Fetcher runs")
        self.S, self.db, self.store, self.grid = S, db, store, grid
        self.discover = discover_fn or make_discover(S); self.read_day = read_day_fn; self.today = today
        self._emit = emit or (lambda line: print(line, flush=True))

    def emit(self, msg):
        stamp = dt.datetime.now().strftime("%H:%M:%S"); line = f"{stamp}  {msg}"; log.info(msg)
        try: self._emit(line)
        except Exception: pass

    # ------------------------------------------------------------------ one month
    def process_month(self, label, force=False, idx=None, total=None, run_start=None):
        S, P = self.S, self.S.processing; t0 = time.time(); tag = f"[{idx}/{total}] " if idx else ""
        first, last = month_bounds(label)
        scenes, skipped = self.discover(self.grid.bounds_lonlat, first, last)
        ids = sorted({s.id for s in scenes}); prior = self.db.get_month(label)
        partial = label >= current_label(self.today)
        if prior and not force and json.loads(prior["scene_ids"]) == ids and prior["status"] != "failed" and bool(prior["partial_period"]) == partial:
            self.emit(f"{tag}{label}  unchanged ({len(ids)} scenes) - skipped"); return {"label": label, "outcome": "skipped", "seconds": time.time() - t0}
        by_day = {}
        for s in scenes: by_day.setdefault(s.datetime.date(), []).append(s)
        warnings = [{"type": "skipped_scene", **x} for x in skipped]
        self.emit(f"{tag}{label}  {len(scenes)} scene(s) on {len(by_day)} day(s)  - reading imagery ({P.workers} parallel)")
        if not scenes:
            status, vf = "no_imagery", None
            if prior and prior["status"] in ("valid", "partial", "all_invalid"): self._write_nodata(label)     # scenes disappeared: clear old values
            self.db.put_month(label, status, [], 0, vf, time.time() - t0, warnings, partial)
            self.emit(f"{tag}{label}  no imagery published  ({time.time()-t0:.1f}s)"); return {"label": label, "outcome": status, "seconds": time.time() - t0}
        self.db.log_scenes(scenes)
        acc = MonthAccumulator((self.grid.height, self.grid.width), self.S.ndvi.high_ndvi_threshold); done_days = failed_days = 0
        gdal = {k: v for k, v in vars(P.gdal).items()}
        with ThreadPoolExecutor(max_workers=int(P.workers)) as ex:
            futs = {ex.submit(self.read_day, v, self.grid, tuple(S.data_source.valid_scl_classes), gdal, int(P.read_retries)): d for d, v in sorted(by_day.items())}
            try:
                for n, f in enumerate(as_completed(futs), 1):
                    d = futs[f]; t1 = time.time()
                    try: arr, entries = f.result()
                    except Exception as e: arr, entries = None, [{"id": str(d), "status": "failed", "reason": f"{type(e).__name__}: {e}"}]
                    for e in entries:
                        if e["status"] in ("failed", "all_invalid", "no_coverage"): warnings.append({"type": "scene_" + e["status"], **{k: e[k] for k in ("id", "reason", "date", "valid_fraction") if k in e}})
                    if arr is None: failed_days += 1
                    else: acc.add(arr); done_days += 1
                    self.emit(f"      day {d}  {len(by_day[d])} scene(s)  {'ok' if arr is not None else 'FAILED'}  ({n}/{len(by_day)} days, {time.time()-t0:.0f}s into month)")
            except BaseException:
                ex.shutdown(wait=False, cancel_futures=True); raise
        if done_days == 0:
            self.db.put_month(label, "failed", ids, 0, None, time.time() - t0, warnings, partial)
            self.emit(f"{tag}{label}  FAILED - no scene could be read (see warnings in metadata / log)"); return {"label": label, "outcome": "failed", "seconds": time.time() - t0}
        res = acc.result(); has = res["n_valid"] > 0; vf = float(has.mean())
        status = "all_invalid" if vf == 0 else ("partial" if vf < P.partial_coverage_below else "valid")
        self.store.write_month(label, res)                     # data first, DB row second: an interrupted month is simply redone
        self.db.put_month(label, status, ids, done_days, vf, time.time() - t0, warnings, partial)
        self.emit(f"{tag}{label}  {status}  coverage {vf*100:.1f}%  {done_days} day(s) used, {failed_days} failed  ({time.time()-t0:.1f}s)")
        return {"label": label, "outcome": status, "seconds": time.time() - t0}

    def _write_nodata(self, label):
        h, w = self.grid.height, self.grid.width
        self.store.write_month(label, {"max_ndvi": np.full((h, w), NODATA_I16, np.int16), "min_ndvi": np.full((h, w), NODATA_I16, np.int16),
                                       "n_valid": np.zeros((h, w), np.uint8), "n_above": np.zeros((h, w), np.uint8)})

    # ------------------------------------------------------------------ many months
    def run(self, months, kind, force=False):
        self.store.ensure_length(label_index(months[-1], self.store.start_year) + 1) if months else None
        rid = self.db.start_run(kind); t0 = time.time(); total = len(months); stats = {"processed": 0, "skipped": 0, "failed": 0, "no_imagery": 0}
        px = self.grid.width * self.grid.height
        self.emit(f"=== {kind.upper()} started: {total} month(s) {months[0] if months else ''}..{months[-1] if months else ''} | grid {self.grid.width}x{self.grid.height} ({px:,} px) | {self.grid.crs} | cloud<={self.S.data_source.max_cloud_percent}% | workers={self.S.processing.workers}")
        consecutive = 0; work_secs = work_months = 0
        try:
            for i, label in enumerate(months, 1):
                try: r = self.process_month(label, force, i, total, t0)
                except KeyboardInterrupt: raise
                except Exception as e:
                    log.exception("month %s failed", label); self.db.put_month(label, "failed", [], 0, None, 0, [{"type": "error", "reason": f"{type(e).__name__}: {e}"}])
                    r = {"label": label, "outcome": "failed", "seconds": 0}; self.emit(f"[{i}/{total}] {label}  ERROR {type(e).__name__}: {e}")
                o = r["outcome"]
                if o == "skipped": stats["skipped"] += 1
                elif o == "failed": stats["failed"] += 1; consecutive += 1
                else:
                    stats["no_imagery" if o == "no_imagery" else "processed"] += 1
                if o != "failed": consecutive = 0
                if o not in ("skipped",): work_secs += r["seconds"]; work_months += 1
                remaining = total - i; eta = (work_secs / work_months) * remaining if work_months and remaining else 0
                self.db.update_run(rid, {**stats, "current": label, "done": i, "total": total, "eta_seconds": int(eta)})
                self.emit(f"      progress {i}/{total} ({100*i/total:.0f}%)  elapsed {hms(time.time()-t0)}  ETA ~{hms(eta)}  | {stats}")
                if consecutive >= int(self.S.processing.max_consecutive_failures):
                    self.emit(f"!!! stopping: {consecutive} months failed in a row. Check your internet connection / catalogue status, then rerun (finished months are kept).")
                    self.db.finish_run(rid, "aborted", stats); return {**stats, "status": "aborted", "seconds": time.time() - t0}
        except KeyboardInterrupt:
            self.emit("=== interrupted by user. Finished months are saved; rerun the same command to resume.")
            self.db.finish_run(rid, "interrupted", stats); return {**stats, "status": "interrupted", "seconds": time.time() - t0}
        status = "completed_with_failures" if stats["failed"] else "completed"
        self.db.finish_run(rid, status, stats)
        self.emit(f"=== {kind.upper()} {status}  in {hms(time.time()-t0)}  | {stats}")
        return {**stats, "status": status, "seconds": time.time() - t0}


def plan_months(S, db, kind, years=None, today=None, force=False):
    """bootstrap: all months of the chosen years up to the last eligible month.  update: missing/failed months + recent re-check window."""
    last = current_label(today) if S.update.include_current_month else last_complete_label(today)
    first = f"{S.data_source.start_year}-01"
    allm = months_between(first, last)
    if years: allm = [m for m in allm if years[0] <= int(m[:4]) <= years[1]]
    if kind == "bootstrap" or force: return allm
    done = {m["month"]: m for m in db.list_months()}
    recheck = set(allm[-int(S.update.recheck_months):]) if S.update.recheck_months else set()
    return [m for m in allm if m not in done or done[m]["status"] == "failed" or m in recheck]
