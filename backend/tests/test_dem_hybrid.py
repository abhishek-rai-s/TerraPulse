import json
import threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import rasterio
from pyproj import CRS, Transformer
from rasterio.transform import from_origin
from shapely.geometry import box

from terrapulse.dem_cache import DemSettings, HybridCellStore, dem_coverage, get_dem
from terrapulse.dem_hybrid import (
    SOURCE_COPERNICUS, SOURCE_GEM15, SOURCE_INTERPOLATED, SOURCE_NODATA, FusionParameters, fuse,
)
from terrapulse.dem_sources import CopernicusCatalog, CopernicusItem
from terrapulse.grid import build_grid
from terrapulse.terrain_source import Gem15Item
from helpers import make_settings


def plane(rows, cols):
    return (200 + 0.05 * rows + 0.02 * cols).astype(np.float32)


# ---- fusion algorithm -----------------------------------------------------------------------------------
def test_fusion_preserves_gem_and_corrects_copernicus_offset_in_gaps():
    rows, cols = np.mgrid[:200, :200]
    truth = plane(rows, cols)
    gem = truth.copy()
    gem[80:120, 80:120] = np.nan
    cop = truth - 7.0                      # a systematic 7 m bias, which the delta must remove
    result = fuse(gem, cop, 15.0, FusionParameters())

    valid = np.isfinite(gem)
    assert np.array_equal(result.dem[valid], gem[valid])
    assert (result.source[valid] == SOURCE_GEM15).all()
    assert (result.source[80:120, 80:120] == SOURCE_COPERNICUS).all()
    assert np.allclose(result.dem[80:120, 80:120], truth[80:120, 80:120], atol=0.01)
    assert result.stats["copernicus_pct"] == pytest.approx(100 * 1600 / 40000)
    assert result.stats["nodata_pct"] == 0
    assert result.stats["flags"] == []


def test_fusion_leaves_sea_and_far_gaps_as_nodata_and_interpolates_small_ones():
    rows, cols = np.mgrid[:200, :200]
    truth = plane(rows, cols)
    gem = truth.copy()
    cop = truth.copy()
    gem[:, 150:] = np.nan                  # coast: Copernicus is the flattened sea surface
    cop[:, 150:] = 0.0
    gem[50:54, 50:54] = np.nan             # a small hole Copernicus does not cover either
    cop[50:54, 50:54] = np.nan
    result = fuse(gem, cop, 15.0, FusionParameters())

    assert (result.source[:, 150:] == SOURCE_NODATA).all() and np.isnan(result.dem[:, 150:]).all()
    assert (result.source[50:54, 50:54] == SOURCE_INTERPOLATED).all()
    assert np.allclose(result.dem[50:54, 50:54], truth[50:54, 50:54], atol=0.5)
    assert result.stats["sea_pct"] == pytest.approx(25.0)


def test_fusion_does_not_extrapolate_delta_beyond_the_limit():
    rows, cols = np.mgrid[:400, :400]
    truth = plane(rows, cols)
    gem = np.full(truth.shape, np.nan, dtype=np.float32)
    gem[:, :20] = truth[:, :20]            # GEM only along the west edge
    cop = truth - 3.0
    params = FusionParameters(max_delta_distance_m=1500, residual_max_distance_m=0)
    result = fuse(gem, cop, 15.0, params)

    distance_m = (np.arange(400) - 19) * 15.0
    supported = distance_m <= 1500
    assert (result.source[:, 20:][:, supported[20:]] == SOURCE_COPERNICUS).all()
    assert (result.source[:, ~supported] == SOURCE_NODATA).all()


def test_fusion_flags_large_corrections():
    rows, cols = np.mgrid[:120, :120]
    truth = plane(rows, cols)
    gem = truth.copy()
    gem[40:80, 40:80] = np.nan
    result = fuse(gem, truth - 25.0, 15.0, FusionParameters())
    assert any(flag.startswith("large_correction") for flag in result.stats["flags"])


def test_fusion_parameters_are_validated():
    with pytest.raises(ValueError):
        FusionParameters(delta_near_m=2000, delta_medium_m=1000)
    with pytest.raises(ValueError):
        DemSettings(source="srtm")


# ---- cache ----------------------------------------------------------------------------------------------
@pytest.fixture
def hybrid_source(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    grid = build_grid(settings)
    lon, lat = settings.region.center_lonlat
    x, y = Transformer.from_crs(4326, grid.crs, always_xy=True).transform(lon, lat)
    cell_id = grid.cell_id(*grid.cell_indices(x, y))

    utm = CRS.from_epsg(32643)
    ux, uy = Transformer.from_crs(4326, utm, always_xy=True).transform(lon, lat)
    transform = from_origin(ux - 12_000, uy + 12_000, 15, 15)
    size = 1600
    rows, cols = np.mgrid[:size, :size]
    truth = plane(rows, cols)
    gem = truth.copy()
    hole = (slice(780, 820), slice(780, 820))          # 600 m reservoir at the AOI centre
    gem[hole] = np.nan
    gem_path = tmp_path / "gem.tif"
    with rasterio.open(gem_path, "w", driver="GTiff", width=size, height=size, count=1, dtype="float32",
                       crs=utm, transform=transform, nodata=np.nan) as dataset:
        dataset.write(gem, 1)
    item = Gem15Item.from_stac("https://example.test/gem-15_test.json", {
        "id": "gem-15_test", "bbox": [lon - 1, lat - 1, lon + 1, lat + 1],
        "properties": {"datetime": "2026-12-02T00:00:00Z"},
        "assets": {"dtm": {
            "href": str(gem_path), "proj:epsg": 32643, "proj:shape": [size, size],
            "proj:transform": list(transform)[:6],
            "raster:bands": [{"name": "dtm", "data_type": "float32", "nodata": "nan", "spatial_resolution": 15.0}],
        }},
    })

    # Copernicus: the same surface 4 m low, on a 1-arcsecond geographic grid.
    west, south, east, north = Transformer.from_crs(utm, 4326, always_xy=True).transform_bounds(
        transform.c, transform.f - 15 * size, transform.c + 15 * size, transform.f)
    step = 1 / 3600
    cop_transform = from_origin(west - 0.01, north + 0.01, step, step)
    width, height = int((east - west + 0.02) / step), int((north - south + 0.02) / step)
    glon, glat = np.meshgrid(cop_transform.c + step * (np.arange(width) + 0.5),
                             cop_transform.f - step * (np.arange(height) + 0.5))
    px, py = Transformer.from_crs(4326, utm, always_xy=True).transform(glon, glat)
    cop = plane((transform.f - py) / 15 - 0.5, (px - transform.c) / 15 - 0.5) - 4.0
    cop_path = tmp_path / "cop.tif"
    with rasterio.open(cop_path, "w", driver="GTiff", width=width, height=height, count=1, dtype="float32",
                       crs="EPSG:4326", transform=cop_transform) as dataset:
        dataset.write(cop.astype(np.float32), 1)
    cop_item = CopernicusItem("Copernicus_test", str(cop_path), (west - 0.01, south - 0.01, east + 0.01, north + 0.01),
                              "2023-04-20T00:00:00Z")
    searches = []
    monkeypatch.setattr(CopernicusCatalog, "items_for_bounds",
                        lambda _self, bounds: searches.append(bounds) or [cop_item])
    return settings, grid, item, cell_id, truth, hole, searches


def test_hybrid_cell_fills_gem_gap_and_is_cached_per_cell(hybrid_source, monkeypatch):
    settings, grid, item, cell_id, truth, hole, searches = hybrid_source
    dem = DemSettings()
    store = HybridCellStore(Path(settings.data_dir), grid, dem)
    first = store.read_cell(item, cell_id)

    assert not first.cache_hit and len(searches) == 1
    values = first.values.filled(np.nan)
    r0, c0 = int(round((item.transform.f - first.transform.f) / 15)), int(round((first.transform.c - item.transform.c) / 15))
    expected = truth[r0:r0 + values.shape[0], c0:c0 + values.shape[1]]
    assert np.isfinite(values).all()
    assert (first.source == SOURCE_COPERNICUS).any() and (first.source == SOURCE_GEM15).any()
    gem_pixels = first.source == SOURCE_GEM15
    assert np.array_equal(values[gem_pixels], expected[gem_pixels])
    assert np.allclose(values[~gem_pixels], expected[~gem_pixels], atol=0.5)

    block_dir = store.block_dir(item, store.block_id(cell_id))
    metadata = json.loads((block_dir / "metadata.json").read_text(encoding="utf-8"))
    for key in ("grid_id", "dataset_name", "primary_source", "secondary_source", "processing_version",
                "generation_date", "crs", "resolution", "extent", "width", "height", "nodata_percentage",
                "gem15_percentage", "copernicus_percentage", "interpolation_percentage", "source_versions"):
        assert key in metadata
    assert metadata["source_versions"]["copernicus"][0]["item_id"] == "Copernicus_test"
    assert metadata["copernicus_percentage"] > 0 and metadata["flags"] == []
    for name in ("copernicus_glo30.tif", "elevation_delta.tif", "source_mask.tif"):
        assert (block_dir / name).exists()
    # every cell of the block that the item covers was stored, not just the requested one
    assert len(list((block_dir / "cells").iterdir())) == len(metadata["cells"]) > 1

    def no_source_reads(*_args, **_kwargs):
        pytest.fail("a cached cell must not re-read GEM-15 or Copernicus")
    monkeypatch.setattr("terrapulse.dem_cache.read_copernicus_on_grid", no_source_reads)
    monkeypatch.setattr("terrapulse.dem_cache.fuse", no_source_reads)
    again = HybridCellStore(Path(settings.data_dir), grid, dem).read_cell(item, cell_id)
    assert again.cache_hit
    np.testing.assert_array_equal(again.values.filled(np.nan), values)
    x, y = cell_id.rsplit("_", 2)[1:]
    neighbour = grid.cell_id(int(x) + 1, int(y)) if store.block_id(grid.cell_id(int(x) + 1, int(y))) == store.block_id(cell_id) \
        else grid.cell_id(int(x) - 1, int(y))
    assert HybridCellStore(Path(settings.data_dir), grid, dem).read_cell(item, neighbour).cache_hit


def test_changed_parameters_use_a_separate_cache(hybrid_source):
    settings, grid, item, cell_id, *_ = hybrid_source
    a = HybridCellStore(Path(settings.data_dir), grid, DemSettings())
    b = HybridCellStore(Path(settings.data_dir), grid,
                        DemSettings(params=FusionParameters(residual_max_distance_m=150)))
    assert a.root != b.root
    a.read_cell(item, cell_id)
    assert not b.read_cell(item, cell_id).cache_hit


def test_concurrent_requests_generate_a_block_once(hybrid_source, monkeypatch):
    settings, grid, item, cell_id, *_ = hybrid_source
    import terrapulse.dem_cache as dem_cache
    calls = []
    real_fuse = dem_cache.fuse
    monkeypatch.setattr(dem_cache, "fuse", lambda *a, **k: calls.append(1) or real_fuse(*a, **k))
    x, y = (int(v) for v in cell_id.rsplit("_", 2)[1:])
    store = HybridCellStore(Path(settings.data_dir), grid, DemSettings())
    same_block = [c for c in (grid.cell_id(x + dx, y) for dx in (-1, 0, 1)) if store.block_id(c) == store.block_id(cell_id)]
    errors = []

    def read(c):
        try:
            HybridCellStore(Path(settings.data_dir), grid, DemSettings()).read_cell(item, c)
        except Exception as exc:   # pragma: no cover - surfaced by the assert below
            errors.append(exc)
    threads = [threading.Thread(target=read, args=(c,)) for c in same_block * 3]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors and len(calls) == 1


def test_get_dem_reports_aoi_composition_and_coverage(hybrid_source, monkeypatch):
    settings, grid, item, cell_id, *_ = hybrid_source
    lon, lat = settings.region.center_lonlat
    monkeypatch.setattr("terrapulse.terrain_source.Gem15Catalog.items_for_bounds", lambda _self, _bounds: [item])
    aoi = box(lon - 0.003, lat - 0.003, lon + 0.003, lat + 0.003)
    dem = DemSettings()

    before = dem_coverage(aoi, grid, settings.data_dir, dem)
    assert before["blocks_total"] >= 1 and before["blocks_cached"] == 0

    loaded = get_dem(aoi, grid, settings.data_dir, dem)
    composition = loaded["metadata"]["composition"]
    assert composition["copernicus_pct"] > 0 and composition["gem15_pct"] > 0
    assert sum(composition.values()) == pytest.approx(100)
    assert loaded["metadata"]["dem_version"] == dem.label
    assert loaded["metadata"]["copernicus_items"] == ["Copernicus_test"]
    assert loaded["valid"][loaded["grid"].aoi_mask].all()
    assert dem_coverage(aoi, grid, settings.data_dir, dem)["blocks_cached"] == before["blocks_total"]

    from terrapulse.terrain import process_terrain_aoi
    products = process_terrain_aoi(aoi, grid, settings.data_dir, dem=dem)
    assert products["metadata"]["dem"]["dem_version"] == dem.label
    assert products["summary"]["valid_aoi_pct"] == 100
    assert "dem_source" in products["rasters"] and "conditioned_elevation_m" in products["rasters"]
