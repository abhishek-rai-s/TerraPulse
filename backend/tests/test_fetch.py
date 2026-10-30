import datetime as dt, json, numpy as np, pytest
from terrapulse.cli import context
from terrapulse.core import from_i16, NODATA_I16
from terrapulse.fetch import Fetcher, plan_months, last_complete_label, current_label
from terrapulse.ingest import read_day
from helpers import *

D = dt.date
def setup(tmp_path, scenes, **kw):
    S = make_settings(tmp_path); lines = []
    S, db, grid, store, f = context(S, emit=lines.append, discover_fn=discover_from(scenes), today=D(2020, 9, 15), **kw)
    return S, db, grid, store, f, lines

def test_months_stored_with_correct_values_and_statuses(tmp_path):
    S0 = make_settings(tmp_path)
    scenes = veg_month(tmp_path, S0, "jan", 2020, 1) + [make_scene(tmp_path, "cl", S0, 2000, 4000, 9, D(2020, 3, 3)),
                                                         make_scene(tmp_path, "half", S0, 2000, 8000, 4, D(2020, 4, 3), half=True)]
    S, db, grid, store, f, lines = setup(tmp_path, scenes)
    r = f.run(["2020-01", "2020-02", "2020-03", "2020-04"], "bootstrap")
    assert r["status"] == "completed" and r["processed"] == 3 and r["no_imagery"] == 1
    st = {m["month"]: m for m in db.list_months()}
    assert [st[m]["status"] for m in ("2020-01", "2020-02", "2020-03", "2020-04")] == ["valid", "no_imagery", "all_invalid", "partial"]
    d = store.read_all("2020-01"); cx = (grid.height // 2, grid.width // 2)
    assert from_i16(d["max_ndvi"])[cx] == pytest.approx(0.75, abs=2e-3) and from_i16(d["min_ndvi"])[cx] == pytest.approx(0.1111, abs=2e-3)
    assert d["n_valid"][cx] == 3 and d["n_above"][cx] == 2
    assert (store.read("2020-02", "max_ndvi") == NODATA_I16).all()
    assert (store.read("2020-03", "n_valid") == 0).all()
    assert 0.3 < st["2020-04"]["valid_fraction"] < 0.7
    text = "\n".join(lines)                                         # progress shown in the backend console
    for token in ("BOOTSTRAP started", "[1/4] 2020-01", "day 2020-01-01", "progress 4/4", "ETA", "elapsed", "completed"): assert token in text, token

def test_same_day_overlap_counts_once(tmp_path):
    S0 = make_settings(tmp_path)
    scenes = [make_scene(tmp_path, "t1", S0, 2000, 4000, 4, D(2020, 1, 5), half=True), make_scene(tmp_path, "t2", S0, 2000, 4000, 4, D(2020, 1, 5))]
    S, db, grid, store, f, _ = setup(tmp_path, scenes); f.run(["2020-01"], "bootstrap")
    assert store.read("2020-01", "n_valid").max() == 1 and db.get_month("2020-01")["n_days"] == 1

def test_resume_after_failure_and_after_interrupt(tmp_path):
    S0 = make_settings(tmp_path); scenes = sum([veg_month(tmp_path, S0, f"m{m}", 2020, m) for m in (1, 2, 3, 4)], [])
    S, db, grid, store, f, lines = setup(tmp_path, scenes)
    inner = discover_from(scenes); bad = {"2020-03"}
    def flaky(bbox, a, b):
        if f"{a.year}-{a.month:02d}" in bad: raise ConnectionError("network down")
        return inner(bbox, a, b)
    f.discover = flaky; months = ["2020-01", "2020-02", "2020-03", "2020-04"]
    r = f.run(months, "bootstrap"); assert r["failed"] == 1 and r["status"] == "completed_with_failures"
    assert db.get_month("2020-03")["status"] == "failed" and db.get_month("2020-04")["status"] == "valid"
    bad.clear(); lines.clear(); r = f.run(months, "bootstrap")                       # resume: only the failed month is redone
    assert r["processed"] == 1 and r["skipped"] == 3 and db.get_month("2020-03")["status"] == "valid"
    # interrupt (Ctrl+C) mid-run, then resume
    S2 = make_settings(tmp_path / "b"); (tmp_path / "b").mkdir(exist_ok=True)
    calls = {"n": 0}
    def rd(*a, **k):
        calls["n"] += 1
        if calls["n"] == 7: raise KeyboardInterrupt()
        return read_day(*a, **k)
    S2, db2, g2, st2, f2, l2 = setup(tmp_path / "b", scenes, read_day_fn=rd)
    r = f2.run(months, "bootstrap"); assert r["status"] == "interrupted" and "interrupted by user" in "\n".join(l2)
    done_before = {m["month"] for m in db2.list_months() if m["status"] == "valid"}; assert 0 < len(done_before) < 4
    f2.read_day = read_day; r = f2.run(months, "bootstrap"); assert r["status"] == "completed" and r["skipped"] == len(done_before)
    assert db2.last_run()["status"] == "completed"

def test_stops_after_consecutive_failures(tmp_path):
    S, db, grid, store, f, lines = setup(tmp_path, [])
    def down(*a): raise ConnectionError("offline")
    f.discover = down; r = f.run(["2020-01", "2020-02", "2020-03", "2020-04", "2020-05"], "bootstrap")
    assert r["status"] == "aborted" and r["failed"] == 3 and "stopping" in "\n".join(lines)

def test_update_only_reprocesses_changed_months(tmp_path):
    S0 = make_settings(tmp_path); scenes = sum([veg_month(tmp_path, S0, f"m{m}", 2020, m) for m in (1, 2, 6, 7)], [])
    S, db, grid, store, f, lines = setup(tmp_path, scenes)
    f.run(["2020-0%d" % m for m in range(1, 9)], "bootstrap")               # Jan..Aug; Aug has no imagery
    plan = plan_months(S, db, "update", today=D(2020, 9, 15))
    assert plan == ["2020-06", "2020-07", "2020-08"]                         # only the 3-month re-check window (everything else done)
    assert last_complete_label(D(2020, 9, 15)) == "2020-08" and current_label(D(2020, 9, 15)) == "2020-09"
    scenes.append(make_scene(tmp_path, "late", S0, 2000, 7000, 4, D(2020, 7, 28)))     # published late
    lines.clear(); r = f.run(plan, "update")
    assert r["processed"] == 1 and r["skipped"] == 2        # July reprocessed; June and (empty) August unchanged
    assert store.read("2020-07", "n_valid").max() == 4
    assert db.get_month("2020-07")["n_scenes"] == 4 and db.last_run("update")["status"] == "completed"
    assert "2020-06  unchanged" in "\n".join(lines)
    # a failed month is always retried by the next update, even outside the window
    db.put_month("2020-02", "failed", [], 0, None, 0, []); assert "2020-02" in plan_months(S, db, "update", today=D(2020, 9, 15))

def test_current_month_flagged_partial_when_included(tmp_path):
    S0 = make_settings(tmp_path); scenes = veg_month(tmp_path, S0, "s", 2020, 9)
    S, db, grid, store, f, _ = setup(tmp_path, scenes); f.run(["2020-09"], "update")
    assert db.get_month("2020-09")["partial_period"] == 1
    S2 = make_settings(tmp_path, update={"include_current_month": True}); 
    assert plan_months(S2, db, "update", today=D(2020, 9, 15))[-1] == "2020-09"
    assert "2020-09" not in plan_months(S, db, "bootstrap", today=D(2020, 9, 15))

def test_read_failures_become_warnings_not_crashes(tmp_path):
    from terrapulse.ingest import SceneRef
    S0 = make_settings(tmp_path); good = make_scene(tmp_path, "ok", S0, 2000, 4000, 4, D(2020, 1, 2))
    bad = SceneRef("bad", dt.datetime(2020, 1, 9, 5), 1, "/nope/r.tif", "/nope/n.tif", "/nope/s.tif", 1e-4, -0.1)
    S, db, grid, store, f, _ = setup(tmp_path, [good, bad]); f.run(["2020-01"], "bootstrap")
    m = db.get_month("2020-01"); assert m["status"] == "valid" and m["n_days"] == 1
    assert any(w["type"] == "scene_failed" and w["id"] == "bad" for w in json.loads(m["warnings"]))
