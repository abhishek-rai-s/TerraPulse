# TerraPulse technical notes

## Architecture

```text
config/settings.toml
        |
FastAPI API ---- SQLite durable job queue ---- worker.py
                                                |
                             Earth Engine monthly products
                                                |
                               sparse cell-month Zarr cache
                                                |
                           analysis.py, maps, reports, ZIP export

Open-Meteo climate services ---- SQLite climate cache
```

HTTP requests enqueue analysis and export work; a separate worker performs raster processing. The only satellite imagery source is Google Earth Engine. Climate data comes from Open-Meteo and is cached separately in the SQLite database.

## Sparse vegetation cache

Storage is `data/store/vegetation/<grid_version>/<product_hash>/<cell_id>/<year>/<month>.zarr`. Each group stores:

| Variable | Type | Meaning | No-data |
|---|---|---|---|
| `max_ndvi`, `min_ndvi` | int16 | Monthly maximum/minimum NDVI multiplied by 10,000 | -32768 |
| `n_valid` | uint8 | Valid daily observations | 0 |
| `n_above` | uint8 | Valid observations above `ndvi.high_ndvi_threshold` | 0 |
| `coverage` | bool | Pixels processed, including no-imagery/cloud-masked pixels | false |

Cells are 1 km squares on the fixed EPSG:7755 grid with 10 m pixels. The cache key includes the grid, India boundary fingerprint, Earth Engine collection, and pixel-affecting settings. Analyses classify the stored metrics at request time, so classification thresholds do not invalidate cached imagery.

For each missing cell-month, Earth Engine builds same-day first-valid mosaics and computes the monthly metrics. Returned four-band GeoTIFFs are validated for dimensions, CRS, affine transform, integer encoding, nodata/count consistency, and month-length limits before the cache is updated. Existing covered pixels are retained.

## SQLite and job lifecycle

SQLite stores analysis records, durable worker jobs, scene acquisition metadata, and the sparse-cell spatial/product index. Analysis and export jobs are claimable, retryable, cancellable, and recovered after worker restart. Use `scripts/jobs.ps1` to inspect or cancel work and `scripts/inspect.ps1` to view cache/database sizes.

The climate service stores Open-Meteo daily values and versioned monthly aggregates in SQLite. Soil moisture and temperature products share daily rows while retaining per-field fetch state, so adding variables does not overwrite previously cached observations.

The optional administrative-boundary overlay builds a SQLite R-tree sidecar index for local GeoPackages. Index entries are invalidated when a source file changes.

## Grid and area calculations

The grid uses EPSG:7755, 10 m pixels, anchor `(4000000, 4000000)` metres, 1 km cells, and version `india_epsg7755_10m_v1`. `INDIA_STATES.gpkg` supplies the supported area. Pixel-area weights correct projection scale when computing area statistics; AOI area uses WGS84 geodesic area.

## Limitations

Live Earth Engine product generation, production quotas, and representative-AOI output still require validation. There is one analysis worker per deployment. Before exposing the API beyond localhost, add authentication, HTTPS/reverse proxy, quotas, and appropriate operational controls.
