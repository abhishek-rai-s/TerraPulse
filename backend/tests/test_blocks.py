import datetime as dt
from types import SimpleNamespace

import numpy as np
import pytest
import zarr
from pyproj import CRS
from shapely.geometry import box, mapping

from helpers import make_settings
from terrapulse.blocks import block_grid, cell_slices, fetch_splitting, group_cells, run_parallel
from terrapulse.db import DB
from terrapulse.grid import build_cell_grid, build_grid
from terrapulse.spatial_cache import CellRasterStore


def pixel_value(grid):
    """A different value for every pixel position, so a cell cut from the wrong place is noticed."""
    x = grid.transform.c + grid.transform.a * (np.arange(grid.width) + .5)
    y = grid.transform.f + grid.transform.e * (np.arange(grid.height) + .5)
    return ((np.floor(x / 10)[None, :] * 7 + np.floor(y / 10)[:, None] * 13) % 9000).astype(np.int16)


def make_cache(tmp_path, size, **processing):
    S = make_settings(tmp_path, processing=processing)
    grid = build_grid(S)
    scene = SimpleNamespace(id="scene", datetime=dt.datetime(2020, 1, 10), red="B4", nir="B8", scl="SCL", baseline="test")
    cache = CellRasterStore(S, DB(S.db_path), grid, discover_fn=lambda *_args: ([scene], []))
    lon, lat = S.region.center_lonlat
    return S, grid, cache, mapping(box(lon - size, lat - size, lon + size, lat + size))


def month_values(grid):
    values = pixel_value(grid)
    count = np.full(values.shape, 2, np.uint8)
    return {"max_ndvi": values, "min_ndvi": values, "n_valid": count, "n_above": count}, [{"id": "scene", "status": "ok"}]


def test_neighbouring_cells_share_requests_and_keep_their_own_pixels(tmp_path):
    S, grid, cache, geometry = make_cache(tmp_path, .008, download_block_cells=2)
    requests = []

    def read(_scenes, subgrid, *_args):
        requests.append((subgrid.width, subgrid.height))
        return month_values(subgrid)

    cache.read_month = read
    cells = cache.request_cells(geometry)
    assert len(cells) >= 4
    assert cache.ensure_request(geometry, ["2020-01"]) == {"2020-01": "valid"}
    assert len(requests) == len(group_cells(cells, 2)) < len(cells)
    assert max(requests) <= (200, 200)
    for ix, iy, cell_grid, _mask in cells:
        arrays, coverage = cache.read_cell(grid.cell_id(ix, iy), "2020-01")
        assert coverage.all()
        np.testing.assert_array_equal(arrays["max_ndvi"], pixel_value(cell_grid))
        stored = zarr.open_group(str(cache.cell_path(grid.cell_id(ix, iy), "2020-01")), mode="r", zarr_format=2)
        np.testing.assert_array_equal(stored["max_ndvi"][:], arrays["max_ndvi"])
    cache.read_month = lambda *_args: pytest.fail("a repeat request must use the cache")
    assert cache.ensure_request(geometry, ["2020-01"]) == {"2020-01": "valid"}


def test_each_cell_of_a_block_gets_its_own_status(tmp_path):
    S, grid, cache, geometry = make_cache(tmp_path, .008)
    cells = cache.request_cells(geometry)
    empty = cells[0]

    def read(_scenes, subgrid, *_args):
        arrays, entries = month_values(subgrid)
        x0, y1 = empty[2].transform.c, empty[2].transform.f
        col, row = round((x0 - subgrid.transform.c) / 10), round((subgrid.transform.f - y1) / 10)
        arrays["n_valid"] = arrays["n_valid"].copy()
        arrays["n_valid"][row:row + 100, col:col + 100] = 0
        return arrays, entries

    cache.read_month = read
    cache.ensure_request(geometry, ["2020-01"])
    rows = {row["cell_id"]: row for row in cache.aoi_products(geometry, ["2020-01"])}
    empty_id = grid.cell_id(empty[0], empty[1])
    assert rows.pop(empty_id)["status"] == "all_invalid"
    assert rows and all(row["status"] == "valid" and row["warnings"] == "[]" for row in rows.values())


def test_stopping_part_way_keeps_finished_blocks(tmp_path):
    S, grid, cache, geometry = make_cache(tmp_path, .008, download_block_cells=1, parallel_downloads=1)
    cache.read_month = lambda _scenes, subgrid, *_args: month_values(subgrid)
    started = []

    def progress(stage, *_args):
        if stage == "cache":
            started.append(stage)
            if len(started) == 3:
                raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        cache.ensure_request(geometry, ["2020-01"], progress)
    assert len(cache.aoi_products(geometry, ["2020-01"])) == 2


def test_block_rejected_as_too_large_is_halved_but_other_errors_are_not_retried():
    cells = [(x, y, "id") for x in range(4) for y in range(4)]
    sizes = []

    def fetch(block):
        sizes.append(len(block))
        if len(block) > 4:
            raise RuntimeError("User memory limit exceeded.")
        return len(block)

    parts = list(fetch_splitting(cells, fetch))
    assert sorted(cell for block, _ in parts for cell in block) == sorted(cells)
    assert all(size == len(block) <= 4 for block, size in parts)
    sizes.clear()

    def offline(block):
        sizes.append(len(block))
        raise RuntimeError("no network")

    with pytest.raises(RuntimeError, match="no network"):
        list(fetch_splitting(cells, offline))
    assert sizes == [16]


def test_block_grid_lines_up_with_its_cells(tmp_path):
    S = make_settings(tmp_path)
    cells = [(3, 7), (5, 6)]
    grid = block_grid(S, cells)
    assert (grid.width, grid.height) == (300, 200)
    for cell in cells:
        rows, cols = cell_slices(cells, cell, 100)
        assert grid.window_transform(rows.start, cols.start) == build_cell_grid(S, *cell).transform


def test_run_parallel_reports_a_failed_job():
    finished = []
    with pytest.raises(ValueError, match="bad"):
        def work(job):
            if job == 2:
                raise ValueError("bad")
            return job
        run_parallel(range(50), work, 1, on_done=lambda _job, result: finished.append(result))
    assert finished == [0, 1]


def test_terrain_windows_from_another_utm_zone_match_a_whole_area_warp():
    from rasterio.transform import from_origin
    from rasterio.warp import Resampling, reproject
    from terrapulse.terrain import assemble_dtm, build_processing_grid
    from terrapulse.terrain_source import TerrainWindow

    grid = build_processing_grid(box(77.96, 27.0, 77.99, 27.03), context_m=300)
    source_crs = CRS.from_epsg(32644)
    from pyproj import Transformer
    west, south, east, north = Transformer.from_crs(grid.crs, source_crs, always_xy=True).transform_bounds(
        grid.transform.c, grid.transform.f - 15 * grid.height, grid.transform.c + 15 * grid.width, grid.transform.f)
    windows = []
    for left in np.arange(west - 100, east + 100, 990):
        for top in np.arange(south - 100, north + 1100, 990):
            rows, cols = np.mgrid[:70, :70]
            values = (200 + (left + 15 * cols) / 500 + (top - 15 * rows) / 700).astype(np.float32)
            windows.append(TerrainWindow("cell", "item", np.ma.array(values), source_crs, from_origin(left, top, 15, 15), False))
    elevation, valid = assemble_dtm(windows, grid)
    expected = np.full(elevation.shape, np.nan, np.float32)
    for window in windows:
        warped = np.full(elevation.shape, np.nan, np.float32)
        reproject(source=window.values.filled(np.nan), destination=warped, src_transform=window.transform,
                  src_crs=source_crs, src_nodata=np.nan, dst_transform=grid.transform, dst_crs=grid.crs,
                  dst_nodata=np.nan, resampling=Resampling.bilinear, init_dest_nodata=True)
        fill = ~np.isfinite(expected) & np.isfinite(warped)
        expected[fill] = warped[fill]
    assert valid.all()
    np.testing.assert_allclose(elevation, expected, atol=0.01)
