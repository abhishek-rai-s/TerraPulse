"""Fuse GEM-15 (primary DTM) with Copernicus GLO-30 (secondary DSM) on one grid.

Ported from the team's hybrid DEM notebook (delta correction and gap filling). TerraPulse uses a modified delta surface fill
inspired by Grohman et al. (2006), with distance-aware interpolation conceptually informed by Tao et al. (2024); it
does not reproduce either paper's method exactly. Full references: config/references.json.
  1. delta = GEM - Copernicus where both are valid;
  2. the delta is smoothed at three Gaussian scales, and each GEM gap pixel takes the scale chosen by its
     distance to the nearest overlap pixel (the raster distance transform);
  3. GEM gaps get Copernicus + delta, but only within max_delta_distance_m of the overlap;
  4. gaps still left within residual_max_distance_m of valid data get a Gaussian-weighted local mean;
  5. anything else stays NoData.
Valid GEM-15 pixels are never changed. Copernicus pixels at or below sea_max_elevation_m inside GEM gaps are
treated as sea and left NoData (GLO-30 flattens the sea to about 0 m), so the coast is not extended into it.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import math

import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter

SOURCE_NODATA, SOURCE_GEM15, SOURCE_COPERNICUS, SOURCE_INTERPOLATED = 0, 1, 2, 3
SOURCE_LABELS = {SOURCE_GEM15: "GEM-15", SOURCE_COPERNICUS: "Corrected Copernicus GLO-30",
                 SOURCE_INTERPOLATED: "Residual interpolation"}


@dataclass(frozen=True)
class FusionParameters:
    delta_near_m: float = 300.0
    delta_medium_m: float = 1000.0
    delta_far_m: float = 3000.0
    max_delta_distance_m: float = 3000.0
    residual_max_distance_m: float = 300.0
    sea_max_elevation_m: float = 0.0
    flag_delta_p95_m: float = 10.0        # review flag: 95th percentile of the |delta| applied in gaps
    flag_boundary_step_m: float = 5.0     # review flag: median step across GEM / filled boundaries

    def __post_init__(self):
        values = asdict(self)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values.values()):
            raise ValueError("Hybrid DEM parameters must be finite numbers")
        if not 0 < self.delta_near_m <= self.delta_medium_m <= self.delta_far_m:
            raise ValueError("Hybrid DEM delta scales must satisfy 0 < near <= medium <= far")
        if self.max_delta_distance_m < 0 or self.residual_max_distance_m < 0:
            raise ValueError("Hybrid DEM distance limits must be non-negative")

    @property
    def context_m(self) -> float:
        """How far outside a block the inputs must be read so pixels near its edge see the same data."""
        return self.max_delta_distance_m + self.residual_max_distance_m

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class FusionResult:
    dem: np.ndarray            # float32, NaN = NoData
    source: np.ndarray         # uint8 SOURCE_* codes
    delta: np.ndarray          # float32 GEM - Copernicus in the overlap, NaN elsewhere
    adaptive_delta: np.ndarray # float32 correction surface (NaN where unsupported)
    stats: dict


def _gaussian_mean(values: np.ndarray, valid: np.ndarray, radius_m: float, pixel_size_m: float) -> np.ndarray:
    """Normalised Gaussian-weighted mean of `values` over `valid` (notebook: interpolate_delta_gaussian)."""
    sigma_px = max(1.0, float(radius_m) / float(pixel_size_m))
    numerator = gaussian_filter(np.where(valid, values, 0.0).astype(np.float32), sigma=sigma_px, mode="constant", cval=0.0)
    denominator = gaussian_filter(valid.astype(np.float32), sigma=sigma_px, mode="constant", cval=0.0)
    out = np.full(values.shape, np.nan, dtype=np.float32)
    good = denominator > 1e-7
    out[good] = numerator[good] / denominator[good]
    return out


def _percentiles(values: np.ndarray, qs) -> list[float] | None:
    values = values[np.isfinite(values)]
    return [float(v) for v in np.percentile(values, qs)] if values.size else None


def _boundary_step(dem: np.ndarray, source: np.ndarray) -> float | None:
    """Median absolute elevation step between 4-neighbours where a GEM pixel touches a filled pixel."""
    steps = []
    for a, b, sa, sb in ((dem[:, :-1], dem[:, 1:], source[:, :-1], source[:, 1:]),
                         (dem[:-1, :], dem[1:, :], source[:-1, :], source[1:, :])):
        edge = ((sa == SOURCE_GEM15) & (sb > SOURCE_GEM15)) | ((sb == SOURCE_GEM15) & (sa > SOURCE_GEM15))
        if edge.any():
            steps.append(np.abs(a[edge] - b[edge]))
    if not steps:
        return None
    return float(np.median(np.concatenate(steps)))


def fuse(gem: np.ndarray, cop: np.ndarray, pixel_size_m: float, params: FusionParameters,
         stats_mask: np.ndarray | None = None) -> FusionResult:
    """Fuse two co-registered elevation arrays (NaN = NoData). `stats_mask` limits the reported shares
    (e.g. to the block without its context ring); the fusion itself always uses the whole array."""
    if gem.shape != cop.shape or gem.ndim != 2:
        raise ValueError(f"GEM-15 and Copernicus grids do not match: {gem.shape} vs {cop.shape}")
    if not math.isfinite(pixel_size_m) or pixel_size_m <= 0:
        raise ValueError("Pixel size must be positive")
    gem = gem.astype(np.float32, copy=False)
    cop = cop.astype(np.float32, copy=False)
    gem_valid = np.isfinite(gem)
    cop_valid = np.isfinite(cop)
    sea = ~gem_valid & cop_valid & (cop <= params.sea_max_elevation_m)
    cop_usable = cop_valid & ~sea
    overlap = gem_valid & cop_valid
    gem_missing = ~gem_valid

    delta = np.full(gem.shape, np.nan, dtype=np.float32)
    delta[overlap] = gem[overlap] - cop[overlap]

    adaptive = np.full(gem.shape, np.nan, dtype=np.float32)
    fill_secondary = np.zeros(gem.shape, dtype=bool)
    if overlap.any() and (gem_missing & cop_usable).any():
        distance_m = distance_transform_edt(~overlap, sampling=(pixel_size_m, pixel_size_m)).astype(np.float32)
        adaptive = _gaussian_mean(delta, overlap, params.delta_near_m, pixel_size_m)
        medium = distance_m > params.delta_near_m
        if medium.any():
            adaptive[medium] = _gaussian_mean(delta, overlap, params.delta_medium_m, pixel_size_m)[medium]
        far = distance_m > params.delta_medium_m
        if far.any():
            adaptive[far] = _gaussian_mean(delta, overlap, params.delta_far_m, pixel_size_m)[far]
        supported = np.isfinite(adaptive) & (distance_m <= params.max_delta_distance_m)
        adaptive[~supported] = np.nan
        fill_secondary = gem_missing & cop_usable & supported

    dem = gem.copy()
    dem[fill_secondary] = cop[fill_secondary] + adaptive[fill_secondary]
    source = np.zeros(gem.shape, dtype=np.uint8)
    source[gem_valid] = SOURCE_GEM15
    source[fill_secondary] = SOURCE_COPERNICUS

    hybrid_valid = np.isfinite(dem)
    fill_residual = np.zeros(gem.shape, dtype=bool)
    if params.residual_max_distance_m > 0 and hybrid_valid.any() and (~hybrid_valid & ~sea).any():
        residual_distance = distance_transform_edt(~hybrid_valid, sampling=(pixel_size_m, pixel_size_m))
        estimate = _gaussian_mean(dem, hybrid_valid, params.residual_max_distance_m, pixel_size_m)
        fill_residual = (~hybrid_valid & ~sea & (residual_distance <= params.residual_max_distance_m)
                         & np.isfinite(estimate))
        dem[fill_residual] = estimate[fill_residual]
        source[fill_residual] = SOURCE_INTERPOLATED

    # Acceptance checks (PRD section 10): these hold by construction, so a failure is a bug, not bad data.
    if not np.array_equal(dem[gem_valid], gem[gem_valid]):
        raise AssertionError("Hybrid DEM changed a valid GEM-15 pixel")
    if (fill_secondary & gem_valid).any():
        raise AssertionError("Copernicus values were used outside GEM-15 gaps")

    region = np.ones(gem.shape, dtype=bool) if stats_mask is None else stats_mask
    total = int(region.sum()) or 1
    applied = adaptive[fill_secondary & region]
    delta_p95 = _percentiles(np.abs(applied), [95])
    step = _boundary_step(dem, np.where(region, source, SOURCE_NODATA))
    flags = []
    if delta_p95 is not None and delta_p95[0] > params.flag_delta_p95_m:
        flags.append(f"large_correction: |delta| p95 {delta_p95[0]:.1f} m > {params.flag_delta_p95_m:g} m")
    if step is not None and step > params.flag_boundary_step_m:
        flags.append(f"boundary_step: median {step:.1f} m > {params.flag_boundary_step_m:g} m")
    overlap_delta = delta[overlap & region]
    stats = {
        "pixels": total,
        "gem15_pct": 100 * float((source[region] == SOURCE_GEM15).sum()) / total,
        "copernicus_pct": 100 * float((source[region] == SOURCE_COPERNICUS).sum()) / total,
        "interpolation_pct": 100 * float((source[region] == SOURCE_INTERPOLATED).sum()) / total,
        "nodata_pct": 100 * float((source[region] == SOURCE_NODATA).sum()) / total,
        "sea_pct": 100 * float((sea & region).sum()) / total,
        "gem15_gap_pct": 100 * float((gem_missing & region).sum()) / total,
        "overlap_pixels": int((overlap & region).sum()),
        "overlap_delta_m": {
            "mean": float(np.mean(overlap_delta)) if overlap_delta.size else None,
            "std": float(np.std(overlap_delta)) if overlap_delta.size else None,
            "p2_p98": _percentiles(overlap_delta, [2, 98]),
        },
        "applied_delta_abs_p95_m": delta_p95[0] if delta_p95 else None,
        "boundary_step_median_m": step,
        "flags": flags,
    }
    return FusionResult(dem, source, delta, adaptive, stats)
