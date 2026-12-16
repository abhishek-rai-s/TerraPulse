"""Load the [intensity] section of TerraPulse's settings.toml."""
from __future__ import annotations

import sys
from typing import Any, Dict, Tuple

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from .engine import Config


def load(settings_path: str = "settings.toml") -> Tuple[Config, Dict[str, Any], str]:
    """Return (engine Config, legacy_cache settings, ee_project)."""
    with open(settings_path, "rb") as f:
        raw = tomllib.load(f)
    s = raw.get("intensity", {})

    seasons = s.get("seasons")
    cfg = Config(
        cache_dir=s.get("cache_dir", "cache/intensity"),
        grid_crs=s.get("grid_crs", "EPSG:7755"),
        pixel=float(s.get("pixel", 10)),
        origin_x=float(s.get("origin_x", 0.0)),
        origin_y=float(s.get("origin_y", 0.0)),
        tile_px=int(s.get("cell_px", 100)),
        fetch_block=int(s.get("fetch_block", 10)),
        max_cloud_pct=int(s.get("max_cloud_pct", 60)),
        valid_scl=tuple(s.get("valid_scl", [4, 5, 6])),
        lulc_asset=s.get("lulc_asset", Config.lulc_asset),
        crops_class=int(s.get("crops_class", 5)),
        green_ndvi=float(s.get("green_ndvi", 0.45)),
        min_above=int(s.get("min_above", 2)),
        n_above_ndvi=float(s.get("n_above_ndvi", 0.40)),
        true_area=bool(s.get("true_area", True)),
        workers=int(s.get("workers", 8)),
    )
    if seasons:
        cfg.seasons = [(name, list(months)) for name, months in seasons.items()]
        covered = sorted(m for _, ms in cfg.seasons for m in ms)
        if covered != list(range(1, 13)):
            raise ValueError("[intensity.seasons] must cover months 1-12 exactly once, got %s"
                             % covered)
    return cfg, s.get("legacy_cache", {}), s.get("ee_project", "")
