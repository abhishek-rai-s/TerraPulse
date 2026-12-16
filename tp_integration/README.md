# Vegetation / crop intensity for TerraPulse

Monthly max NDVI rule on the existing 1 km cell grid (EPSG:7755, 10 m pixels).

## Rules (one test for months and seasons)
For a month, or a season (its months combined: highest max, summed counts):
- vegetated = (n >= 2 AND max NDVI > 0.45 AND >= 2 observations > 0.40)
  OR (n == 1 AND max NDVI > 0.45)
- not vegetated = has data, not vegetated; no data = no observation
- Year: number of vegetated seasons (0-4); no data if no season had data
- Observations: one per day (same-day images combined), SCL 4/5/6, scenes <= 60 % cloud
- Cropland: Esri 10 m LULC "Crops", same year (newest map for later years)
- Areas: pixel-centre AOI rule, true ground area; `total_ha` (all land) and `crop_ha`

## Install
1. Copy the `intensity/` folder into the TerraPulse source tree.
2. Paste `settings_intensity.toml` into `settings.toml` and set:
   - `origin_x`, `origin_y`, `cell_px` so cell edges match the existing 1 km grid
   - `[intensity.legacy_cache]` `path_template`, `cell_id_template`, `band`,
     `nodata`, `scale` so they describe the existing monthly cache files
   - `ee_project`
3. Requirements: `earthengine-api numpy rasterio shapely pyproj` (Python >= 3.11, or `tomli`).

## Use
```python
from intensity import service

service.init("settings.toml")                        # once at startup

res = service.run(aoi_geojson, 2017, 2025, out_dir="out/aoi_42", prefix="aoi_42")
res["summary"][2024]["cropping_intensity"]          # original pipeline's names
res["change"]                                       # first vs last own-mask year
res["files"]                                        # monthly / seasonal / annual CSV, GeoTIFF

service.prewarm(district_geojson, 2017, 2025)       # fill the cache in the background
```
Command line:
```
python -m intensity cells   aoi.geojson                  # cells the AOI touches (no EE)
python -m intensity run     aoi.geojson 2017 2025 --out out/aoi
python -m intensity prewarm district.geojson 2017 2025
```

## How data is found for a cell and year
1. Compact cache (`cache_dir`): 36 uint8 bands per cell-year
   (monthly max NDVI, valid days, days with NDVI > 0.40).
2. Existing monthly cache, through `[intensity.legacy_cache]`: converted once
   to the compact cache. Each GeoTIFF is checked to sit exactly on its cell.
3. Earth Engine: `computePixels`, 10 x 10 cells per request, in parallel.
   Every cell of a fetched block is stored.

Changing the AOI only reads or fetches cells it has not touched before.

## Outputs
- `<prefix>_monthly_area_<y0>_<y1>.csv`  year, month, class, total_ha, crop_ha, ...
- `<prefix>_seasonal_area_<y0>_<y1>.csv` year, season, class, total_ha, crop_ha, ...
- `<prefix>_annual_area_<y0>_<y1>.csv`   seasons_0..4, no_data, vegetated_1plus,
  multi_season_2plus, intensity_index
- `<prefix>_crop_intensity_<y0>_<y1>.tif` one band per year: 0-4 seasons,
  253 no data, 254 not cropland, 255 outside AOI

## Test
`python tests/test_integration.py` runs the whole path offline with a
simulated legacy cache and simulated Earth Engine.
