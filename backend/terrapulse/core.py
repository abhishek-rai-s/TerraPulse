"""Pure, independently testable vegetation functions. Stored monthly layers (per pixel):
   max_ndvi int16, min_ndvi int16 (NDVI x 10000, -32768 = nodata), n_valid uint8, n_above uint8 (valid obs > high threshold)."""
from __future__ import annotations
from dataclasses import dataclass, asdict
import numpy as np

SCALE = 1e-4
NODATA_I16 = -32768
CLASS_NONVEG, CLASS_VEG, CLASS_NODATA = 0, 1, 255

# Vegetation classification rules ([classification] rule in settings.toml). One test, applied to a month and to a
# season (its months combined: highest max NDVI, summed observation counts); observations are one per day.
#   max_count  n >= 2: max NDVI > max_ndvi and at least min_high_obs observations > high_ndvi
#              n == 1: max NDVI > max_ndvi
#              A single bright observation among several is not enough; evergreen vegetation passes every season.
#   amplitude    earlier rule: max_count plus max - min NDVI > amplitude (n >= 2). Analyses saved without a rule used it.
#   monthly_max  superseded: max NDVI > max_ndvi only (one bright observation is enough). Kept so analyses saved
#                with it are still drawn and exported as they were computed.
# Not vegetated = has an observation but fails the test; no data = no valid observation.
RULE_MAX_COUNT, RULE_AMPLITUDE, RULE_MONTHLY_MAX = "max_count", "amplitude", "monthly_max"
RULES = (RULE_MAX_COUNT, RULE_AMPLITUDE, RULE_MONTHLY_MAX)
LEGACY_RULE = RULE_AMPLITUDE           # rule of analyses saved before [classification] rule existed

@dataclass(frozen=True)
class Thresholds:
    max_ndvi: float = 0.45
    amplitude: float = 0.20
    min_ndvi: float = 0.40
    min_high_obs: int = 2
    high_ndvi: float = 0.40
    require_min_ndvi: bool = False     # optional independent rule; conflicts with the amplitude rule, hence off by default
    rule: str = RULE_MAX_COUNT         # see RULES; amplitude, min_ndvi and require_min_ndvi only apply to "amplitude"
    def as_dict(self): return asdict(self)


def ndvi(red, nir, *, scale=1e-4, offset=-0.1, red_nodata=None, nir_nodata=None):
    """NDVI from DN arrays. Reflectance = DN*scale+offset. Invalid denominator / nodata -> NaN (never 0)."""
    r = np.asarray(red, dtype=np.float32); n = np.asarray(nir, dtype=np.float32)
    bad = ~np.isfinite(r) | ~np.isfinite(n)
    if red_nodata is not None: bad |= (np.asarray(red) == red_nodata)
    if nir_nodata is not None: bad |= (np.asarray(nir) == nir_nodata)
    r = r * np.float32(scale) + np.float32(offset); n = n * np.float32(scale) + np.float32(offset)
    den = n + r; bad |= np.abs(den) < 1e-6
    out = np.full(r.shape, np.nan, dtype=np.float32); ok = ~bad
    out[ok] = (n[ok] - r[ok]) / den[ok]
    out[(out < -1) | (out > 1)] = np.nan
    return out


def from_i16(a):
    out = np.asarray(a).astype(np.float32) * np.float32(SCALE); out[np.asarray(a) == NODATA_I16] = np.nan; return out


def classify(max_v, min_v, n_valid, n_high, th: Thresholds):
    """-> (class uint8: 0 non-veg / 1 veg / 255 nodata, limited_obs uint8). Inputs: float NDVI arrays and integer counts.
    No data = no valid observation in the period."""
    cls = np.full(max_v.shape, CLASS_NODATA, dtype=np.uint8); limited = np.zeros(max_v.shape, dtype=np.uint8)
    multi, single = n_valid >= 2, n_valid == 1
    if th.rule not in RULES: raise ValueError(f"Unknown vegetation rule {th.rule!r}; expected one of {RULES}")
    if th.rule == RULE_MONTHLY_MAX:
        with np.errstate(invalid="ignore"):
            veg = max_v > th.max_ndvi
        cls[n_valid >= 1] = CLASS_NONVEG; cls[(n_valid >= 1) & veg] = CLASS_VEG
        limited[single] = 1
        return cls, limited
    with np.errstate(invalid="ignore"):
        veg_multi = (max_v > th.max_ndvi) & (n_high >= th.min_high_obs)
        if th.rule == RULE_AMPLITUDE:
            veg_multi &= (max_v - min_v) > th.amplitude
            if th.require_min_ndvi: veg_multi &= (min_v >= th.min_ndvi)
        veg_single = max_v > th.max_ndvi
    cls[n_valid >= 1] = CLASS_NONVEG
    cls[multi & veg_multi] = CLASS_VEG; cls[single & veg_single] = CLASS_VEG
    limited[single] = 1
    return cls, limited
