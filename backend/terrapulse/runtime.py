"""Shared analysis runtime selection for API and worker processes."""
from .grid import build_grid, build_national_grid
from .spatial_cache import CellRasterStore
from .store import RegionStore, StoreError, StoreMismatch
from .fetch import current_label


def analysis_runtime(settings, db):
    if settings.cache.mode == "legacy":
        if settings.data_source.provider == "gee":
            raise ValueError("The GEE monthly-product provider requires cache.mode='sparse'")
        grid = build_grid(settings)
        store = RegionStore(settings, grid).open(current_label(), create=False)
        return grid, store, "legacy"
    settings.load_india_boundary()
    grid = build_national_grid(settings)
    return grid, CellRasterStore(settings, db, grid), "sparse"
