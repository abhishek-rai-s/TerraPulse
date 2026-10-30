# TerraPulse technical notes

## Architecture

```
config/settings.toml  (single source of fixed variables)
        |
 api.py (FastAPI) ── persistent SQLite job queue ── worker.py
                                                       |
                                         CellRasterStore (sparse fixed cells)
                                      /                  \
        provider=stac: ingest.py + MonthAccumulator    provider=gee: gee.py monthly products
                                      \                  /
                                versioned cell-month Zarr
                                         |
                       analysis.py (existing monthly/seasonal/annual logic)
                                         |
                          map layers, charts, stats, ZIP export
```

No HTTP request performs analysis or export raster work. The API queues durable SQLite jobs and a separate worker processes them; the UI polls persistent status.

## Store schema (`data/store/monthly.zarr`, Zarr v2, schema_version 1)

Variables, each `(time, y, x)`, chunks `(1, 512, 512)`, Blosc zstd (level from settings) with bit-shuffle:

| variable                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | dtype | meaning                                                      | nodata |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----- | ------------------------------------------------------------ | ------ |
| `max_ndvi`, `min_ndvi`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | int16 | NDVI x 10000 of the max/min valid observation in the month   | -32768 |
| `n_valid`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | uint8 | number of valid (cloud-free, mosaicked per day) observations | 0      |
| `n_above`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | uint8 | valid observations with NDVI > `ndvi.high_ndvi_threshold`  | 0      |
| Time axis = every month from `data_source.start_year`-01 (grows with `resize`). Attributes: `store_hash`, `crs`, `transform`, `shape_hw`, `pixel_size`, `bounds_lonlat`, `scale`, `valid_scl_classes`, `max_cloud_percent`. The store is opened with a hash check; mismatched settings raise a clear error instead of mixing data. A month is written to the store first and recorded in SQLite second, so an interrupted month is simply redone. Months without data stay at nodata; the DB distinguishes `no_imagery`, `all_invalid` (cloud-masked), `partial`, `valid`, `failed`. |       |                                                              |        |
| **Data contract**: `write_month` takes a *dict of four 2-D arrays* with exact dtypes and shape, and rejects anything else (including a list of dicts) with a precise message - the original list-vs-dict bug class.                                                                                                                                                                                                                                                                                                                                                                                        |       |                                                              |        |

## Grid and areas

The grid uses EPSG:7755, 10 m pixels, anchor (4000000, 4000000), 1 km cells and version `india_epsg7755_10m_v1`. `INDIA_STATES.gpkg` supplies the India support outline. Grid pixels align to the fixed anchor; pixel area weights correct for local projection scale. See `docs/india-grid-queue.md` for the edge-distortion check and the current extent limit. Source scenes are warped onto this grid with nearest-neighbour; SCL (20 m) is resampled to the grid.

## Administrative boundaries

The optional map overlay reads `INDIA_STATES.gpkg`, `INDIA_DISTRICTS.gpkg`, `INDIA_SUB_DISTRICTS.gpkg`, and `INDIA_VILLAGES.gpkg` from `data/Shapefiles`. On first use of each source, `/api/boundaries` builds a persistent SQLite R-tree sidecar (`.terrapulse-boundaries.sqlite3`) containing compressed geometries and bounding boxes. File size and modification time invalidate stale index entries. Each debounced map move queries candidate features by viewport, clips and simplifies them for the current zoom, then returns only visible boundary lines. States are shown at every zoom; districts appear from zoom 5, sub-districts from zoom 7, and villages from zoom 11. The UI presents all levels under one **Administrative Boundaries** checkbox with distinct line symbology. The endpoint is independent of analysis and imagery-store availability.

The Analysis panel has Vegetation, Summary report (WIP), and Climatology views. Climatology calls the configured Open-Meteo Historical Weather API for the same AOI and global year range. ERA5 supplies daily precipitation; ERA5-Land supplies daily 2 m temperatures and the supported volumetric soil-moisture means for 0–7, 7–28, 28–100, and 0–100 cm. Rainfall and ERA5-Land use separate product grids and cache cells. AOI values are weighted by exact intersected cell area in an equal-area projection.

The SQLite `openmeteo_daily` table retains climate and soil fields together. `soil_moisture_fetched` distinguishes a successfully retrieved null from a soil variable that has never been requested; upserts update requested fields only, preserving existing cache values. Monthly aggregates are versioned and `soil_moisture_processed` tracks migration/reaggregation. The service fills calendar-month cache ranges, then calculates partial boundary months from the selected daily rows so a previous partial query cannot contaminate later date ranges. Missing and unavailable values remain null.

The Soil Moisture view uses the three non-overlapping layers (0–7, 7–28, 28–100 cm) in surface-to-deep order for its depth profile and monthly box plots. The provider's 0–100 cm mean is reported separately for the overall profile average. Annual/seasonal summaries weight each monthly AOI mean by valid area-days. Wettest and driest TerraPulse seasons are selected from mean monthly rainfall within the requested period, using the configured season-to-month mapping in settings. Box-plot samples are complete-year AOI monthly means by calendar month, not daily observations; the view labels this limitation. Rainfall and temperature map overlays are hidden.

## Quality rules

Only SCL classes in `valid_scl_classes` (default 4, 5, 6) count; footprint/nodata pixels are invalid. Scale/offset come from each asset's `raster:bands`; if absent the scene is skipped and logged ("refusing to guess"). Scenes from the same date are mosaicked before accumulation so overlapping tiles do not count as extra observations.

## Classification (applied at query time, `core.classify`)

> =2 valid observations: vegetation if `max > max_ndvi_threshold` and `max-min > amplitude_threshold` and `n_above >= min_high_ndvi_observations`. 1 observation: `max > max_ndvi_threshold` (flagged limited). 0: no data. `min_ndvi_threshold` is an optional independent rule (`require_min_ndvi`, default off) because it contradicts the amplitude rule. 
> **Seasonal classification** aggregates the monthly maximum NDVI by maximum, monthly minimum NDVI by minimum, and monthly valid/high-NDVI observation counts by sum, then applies these same rules. A season with one valid observation follows the single-observation rule. Seasonal vegetation share remains a separate descriptive statistic (vegetation months / valid months). **Annual categories** count how many configured seasons classify a pixel as vegetation: 0 (no season), 1 (single), 2 (double), 3 (triple), or 4 (all year). Seasons with no valid observations are ignored; if all seasons are missing, the annual pixel is no-data. The annual chart shows AOI area in each category, and the annual map and `annual_vegetation_seasons_<year>.tif` use the same category colors. This is a rule-based indicator, not a validated land-cover map.

## Updates, idempotency, provenance

`plan_months('update')` = months not done or failed + the last `recheck_months`. `process_month` re-searches the catalogue and skips the month if the scene-ID set is unchanged (and partial-period flag unchanged). `store_months` keeps status, scene IDs, days used, coverage, seconds, warnings, timestamp; `scene_log` keeps scene hrefs; `runs` keeps each bootstrap/update with status and counters. Analyses are cached by hash of (area, years, classification, seasons) plus a signature of the involved months; any month reprocessed invalidates the cache.

## Security

Binds to `server.host` (127.0.0.1). CORS limited to `server.origins`, GET/POST only. Uploads: size cap, extension allow-list, shapefile zip members restricted to `.shp/.shx/.dbf/.prj/.cpg`, path traversal rejected, nothing written to disk. Downloads are served only for analysis IDs in the database and fixed file names. Areas are limited by `limits.max_aoi_km2`. Before exposing beyond localhost you need authentication, HTTPS/reverse proxy, quotas and a real job queue. Basemap tile providers (CARTO, OSM, Esri) have their own usage terms; the public OSM server is for light use.

## Scaling path

SQLite -> PostgreSQL; store -> object storage (Zarr on S3 via fsspec). `gee.py` is the configured satellite provider and computes the four monthly metrics server-side before the sparse cell cache write. STAC remains available as the alternate provider. See `india-grid-queue.md` for GEE authentication, product metadata and validation status.

## Limitations

No real-imagery verification yet; STAC asset/metadata layout assumed (Earth Search v1); nearest-neighbour resampling and no co-registration checks; thresholds uncalibrated; scene revisions under an unchanged ID are not detected; one analysis worker; map overlays are PNG previews (max 1600 px), not tiles; ZIP export of many monthly rasters for the whole region over many years can take minutes and several GB.
