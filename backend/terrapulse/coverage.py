"""Which 1 km cells hold cached data, for the map's coverage layer."""
from __future__ import annotations

import math
import threading
from collections import defaultdict

import numpy as np
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely import transform as transform_geometry

PRODUCTS = ("vegetation", "water", "area_profile")
MAX_FEATURES = 4000


class CoverageIndex:
    """Per-cell years of cached data, kept in memory until new data is stored.

    The map asks again after every move, so a request only has to pick and group the visible cells."""

    def __init__(self, S, db, groundwater):
        self.S, self.db, self.groundwater = S, db, groundwater
        self._lock = threading.Lock()
        self._versions = {}
        self._products = {}
        self._districts = []
        self._cells = {}

    def cells(self):
        """{(ix, iy): {"years": {product: [...]}, "months": count, "groundwater": {year: month bits}}}"""
        with self._lock:
            products = self.db.cell_products_version()
            districts = self.groundwater.coverage_version()
            if products != self._versions.get("products"):
                self._products = self._load_products()
            if districts != self._versions.get("districts"):
                self._districts = self._load_districts()
            if {"products": products, "districts": districts} != self._versions:
                self._cells = self._combine()
                self._versions = {"products": products, "districts": districts}
            return self._cells

    def _load_products(self):
        found = {}
        prefix = self.S.grid.version + "_"
        for product in PRODUCTS:
            for row in self.db.cell_coverage_years(self.S.grid.version, product=product):
                try:
                    ix, iy = (int(value) for value in row["cell_id"].removeprefix(prefix).split("_", 1))
                except (ValueError, AttributeError):
                    continue
                cell = found.setdefault((ix, iy), {"years": {name: [] for name in PRODUCTS}, "months": 0})
                cell["years"][product].append(int(row["year"]))
                cell["months"] += int(row["months"])
        return found

    def _load_districts(self):
        forward = Transformer.from_crs(4326, self.S.grid.crs, always_xy=True)
        districts = []
        for geometry, months in self.groundwater.coverage_districts((-180, -90, 180, 90)):
            bits = defaultdict(int)
            for month in months:
                year, number = month.split("-")
                bits[int(year)] |= 1 << (int(number) - 1)
            projected = transform_geometry(geometry, lambda coords: np.column_stack(
                forward.transform(coords[:, 0], coords[:, 1])))
            districts.append((projected, dict(bits)))
        return districts

    def _combine(self):
        cells = {key: {**cell, "groundwater": {}} for key, cell in self._products.items()}
        if not cells or not self._districts:
            return cells
        (ox, oy), size = self.S.grid.origin_m, float(self.S.grid.cell_size_m)
        keys = np.array(list(cells), dtype=np.int64)
        for geometry, bits in self._districts:
            west, south, east, north = geometry.bounds
            x0, x1 = math.floor((west - ox) / size), math.floor((east - ox) / size)
            y0, y1 = math.floor((south - oy) / size), math.floor((north - oy) / size)
            near = keys[(keys[:, 0] >= x0) & (keys[:, 0] <= x1) & (keys[:, 1] >= y0) & (keys[:, 1] <= y1)]
            if not len(near):
                continue
            # One raster of the whole district, with a pixel per cell.
            touched = rasterize([(geometry, 1)], out_shape=(y1 - y0 + 1, x1 - x0 + 1),
                                transform=from_origin(ox + x0 * size, oy + (y1 + 1) * size, size, size),
                                fill=0, all_touched=True, dtype="uint8").astype(bool)
            for ix, iy in near[touched[y1 - near[:, 1], near[:, 0] - x0]].tolist():
                months = cells[ix, iy]["groundwater"]
                for year, value in bits.items():
                    months[year] = months.get(year, 0) | value
        return cells

    def features(self, west, south, east, north):
        """GeoJSON of the cells in view, grouped into larger blocks when zoomed out."""
        bounds = Transformer.from_crs(4326, self.S.grid.crs, always_xy=True).transform_bounds(
            west, south, east, north, densify_pts=21)
        (ox, oy), size = self.S.grid.origin_m, float(self.S.grid.cell_size_m)
        min_x, max_x = math.floor((bounds[0] - ox) / size), math.floor((bounds[2] - ox) / size)
        min_y, max_y = math.floor((bounds[1] - oy) / size), math.floor((bounds[3] - oy) / size)
        cells = self.cells()
        view_span_m = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
        visible = sum(min_x <= ix <= max_x and min_y <= iy <= max_y for ix, iy in cells)
        aggregated = visible > MAX_FEATURES or view_span_m > 250_000
        # Pick a block size that remains visible at the current extent, even
        # when only a few isolated cells are cached.
        target_block_m = min(100_000, max(1_000, view_span_m / 100))
        factor = max(1, math.ceil(target_block_m / size)) if aggregated else 1
        while True:
            bins = {}
            for (ix, iy), cell in cells.items():
                bx, by = ix // factor, iy // factor
                if (bx * factor <= max_x and (bx + 1) * factor - 1 >= min_x
                        and by * factor <= max_y and (by + 1) * factor - 1 >= min_y):
                    bins.setdefault((bx, by), []).append((ix, iy, cell))
            if len(bins) <= MAX_FEATURES:
                break
            aggregated = True
            factor *= 2
        outlines, cached_bounds = self._outlines(bins, factor)
        features = [{
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [outline]},
            "properties": {**self._summary(key, members, factor, aggregated), "cached_bounds": extent},
        } for (key, members), outline, extent in zip(bins.items(), outlines, cached_bounds)]
        years = sorted({year for feature in features for year in feature["properties"]["years"]})
        message = ("Showing the share of cached cells at this zoom level." if aggregated else
                   None if features else "No cached data in this map view yet.")
        return {"type": "FeatureCollection", "features": features, "years": years, "message": message,
                "aggregated": aggregated, "resolution_km": factor if aggregated else 1}

    def _outlines(self, bins, factor):
        """Longitude/latitude outline of every block, and the extent of the cached cells inside it."""
        if not bins:
            return [], []
        inverse = Transformer.from_crs(self.S.grid.crs, 4326, always_xy=True)
        (ox, oy), size = self.S.grid.origin_m, float(self.S.grid.cell_size_m)
        blocks = np.array(list(bins), dtype=np.float64)
        ring = np.array([(1, 0), (1, 1), (0, 1), (0, 0), (1, 0)], dtype=np.float64)
        corners = (blocks[:, None, :] + ring) * factor * size + (ox, oy)
        outlines = np.stack(inverse.transform(corners[..., 0], corners[..., 1]), axis=-1).tolist()

        cells = np.array([(ix, iy) for members in bins.values() for ix, iy, _cell in members], dtype=np.float64)
        square = np.array([(0, 0), (0, 1), (1, 0), (1, 1)], dtype=np.float64)
        corners = (cells[:, None, :] + square) * size + (ox, oy)
        lons, lats = inverse.transform(corners[..., 0], corners[..., 1])
        counts = np.array([len(members) for members in bins.values()])
        starts = np.cumsum(counts) - counts
        extents = np.column_stack([np.minimum.reduceat(lons.min(axis=1), starts), np.minimum.reduceat(lats.min(axis=1), starts),
                                   np.maximum.reduceat(lons.max(axis=1), starts), np.maximum.reduceat(lats.max(axis=1), starts)])
        return outlines, extents.tolist()

    def _summary(self, key, members, factor, aggregated):
        per_product = {product: sorted({year for _, _, cell in members for year in cell["years"][product]})
                       for product in PRODUCTS}
        groundwater_years = sorted({year for _, _, cell in members for year in cell["groundwater"]})
        product_years = sum(len(years) for _, _, cell in members for years in cell["years"].values())
        water_level_years = sum(len(cell["groundwater"]) for _, _, cell in members)
        # Average over the four products: the three rasters and groundwater.
        average = (product_years + water_level_years) / 4 / len(members)
        return {
            "cell_id": (f"aggregate_{factor}km_{key[0]}_{key[1]}" if aggregated
                        else f"{self.S.grid.version}_{key[0]}_{key[1]}"),
            "year_count": round(average) if aggregated else round(average, 1),
            "years": sorted({*groundwater_years, *(year for years in per_product.values() for year in years)}),
            "vegetation_years": per_product["vegetation"],
            "water_years": per_product["water"],
            "lulc_years": per_product["area_profile"],
            "groundwater_years": groundwater_years,
            "months": sum(cell["months"] + sum(bits.bit_count() for bits in cell["groundwater"].values())
                          for _, _, cell in members),
            "aggregated": aggregated,
            "covered_cells": len(members), "total_cells": factor * factor,
            "coverage_pct": round(len(members) / (factor * factor) * 100, 2),
        }
