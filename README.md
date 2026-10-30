<img src="frontend/public/logo.svg" width="52" align="left" alt="TerraPulse logo"/>

# TerraPulse

India-wide vegetation monitoring from Sentinel-2 imagery. AOIs are processed on demand and only requested 1 km cells/months are added to the local Zarr cache. Python/FastAPI + React/Leaflet. STAC and Google Earth Engine sources

## How it works

```
 each user request
 AOI + year range  -------------> queue missing cell-month pixels ---> reuse cached coverage
                                      durable SQLite worker            analysis + maps + ZIP
```

* **Incremental spatial cache.** Analysis requests inspect coverage per 1 km cell and completed month. The worker fetches only missing pixel coverage, then retains compatible cell-month Zarr products for later AOIs. The app never bootstraps the India raster as one dataset.
* **Classification is applied at query time**, from stored per-month max/min NDVI and observation counts. Changing a threshold in `config\settings.toml` takes effect immediately, with no re-download.

## Quick start (Windows PowerShell, from this folder)

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup.ps1                  # venv + dependencies + checks config\settings.toml  (safe to re-run)
.\scripts\run-tests.ps1              # 46 backend + 25 frontend tests
.\scripts\run-smoke.ps1 -Real        # FIRST REAL-DATA CHECK: one month, 2 km box, temp folder (needs internet)

.\scripts\start-backend.ps1          # API plus separate durable SQLite worker -> http://127.0.0.1:8000
# powershell -ExecutionPolicy Bypass -File ".\scripts\start-frontend.ps1"
.\scripts\start-frontend.ps1         # terminal 2 -> http://127.0.0.1:5173
```

See [the India grid and durable queue notes](docs/india-grid-queue.md) for the fixed grid definition, projection check, queue lifecycle, and on-demand sparse-cache behavior.

Python 3.12-3.14 and Node.js LTS are required. `setup.ps1` creates and reuses `.venv`.

## On-demand processing

No national pre-download is needed. Start the backend and worker, draw or upload an AOI anywhere inside India, choose years, and submit. The durable queue checks existing cell-month pixel coverage and processes only missing coverage. The first request can take time; later overlapping AOIs reuse cached cells. The worker fetches imagery through the configured provider: GEE calculates monthly products, while STAC uses the local daily-raster path.

## Cache lifecycle

Only completed calendar months are eligible. The queue retries transient processing failures and resumes abandoned jobs after worker restart. A change to the source, grid version, or pixel-processing settings creates a new compatible-product key; old cell products remain available until manually removed.

## One settings file: `config\settings.toml`

Every fixed variable lives there, with comments: CRS (`EPSG:7755`), 10 m pixel size, fixed origin, 1 km cell size, grid version, India boundary source, max cloud %, valid SCL classes, NDVI/classification thresholds and rules, seasons, workers, update schedule, limits, basemaps.

* Sections marked **[STORE]** define cached-product compatibility (grid, data source, cloud limit, SCL classes, high_ndvi_threshold). A change creates a new product key; old products are not mixed with new products. Sparse mode does not require a national bootstrap.
* Everything else (classification, seasons, limits, basemaps, export options) applies on the next start with **no re-download**.

## Using the app (one page)

1. **Area**: draw or upload a polygon/rectangle anywhere inside India, or enter coordinates. Large areas remain bounded by the configured per-request limit; there is no whole-country cache operation.
2. **Years**: select the analysis period (within the configured source date range).
3. **Run analysis**, then browse the map layers (vegetation, max NDVI, season, year) with period stepper, opacity and legend; read monthly/seasonal/annual charts and four KPIs. The **Administrative Boundaries** checkbox overlays state, district, sub-district, and village boundaries from `data\Shapefiles`, with detail increasing as you zoom in. Basemaps: Light (CARTO, default), OpenStreetMap, Satellite (Esri).
4. **Download all (ZIP)**: CSVs, `metadata.json` (all settings, thresholds, per-month status and scene IDs, definitions), `aoi.geojson`, and GeoTIFFs (annual, seasonal, monthly classes) in EPSG:7755. The screen shows only what a user needs; the detail is in `metadata.json`.

The Analysis results panel includes **Vegetation**, a **Summary report (WIP)**, and **Climatology**. Climatology inherits the same AOI and global year range, with Rainfall, Temperature and Soil Moisture views. Values are weather-model/reanalysis estimates, not physical rain-gauge measurements.

### Open-Meteo historical climate data

TerraPulse retrieves daily values through the Open-Meteo Historical Weather API from FastAPI. Rainfall uses ERA5 at 0.25° (~25 km); mean, maximum and minimum 2 m temperature and soil moisture use ERA5-Land at 0.1° (~11 km). Rainfall remains on ERA5 because the selected ERA5-Land product does not provide the required precipitation variable. Soil moisture uses the daily means for 0–7, 7–28, 28–100 and 0–100 cm; the first three non-overlapping layers form the depth profile, while the provider's 0–100 cm mean is reported separately. The backend uses `Asia/Kolkata`, batches up to 20 coordinates per request, caches daily values and monthly aggregates in SQLite, and fetches only missing dates. It preserves previously cached climate values when soil fields are added and computes partial boundary months from their exact daily observations. Each product uses its own sampling grid; AOI cell values are weighted by exact overlap area in an equal-area projection. Climate map overlays are currently hidden. Rainfall sums daily totals into mm/month; temperatures and volumetric soil moisture are averaged over valid daily observations. Climate annual totals require complete years, and monthly distributions use complete months. An AOI smaller than a grid cell uses its intersecting representative grid cell.

The soil-moisture view reports the selected-period 0–100 cm profile average, surface and deepest-layer averages, and a comparison of the rainfall-wettest and rainfall-driest configured TerraPulse seasons. Its three-layer profile can be filtered by year and season. Monthly box plots use complete-year AOI monthly means as observations, not daily samples; unavailable measurements remain missing rather than zero.

The standard public endpoint is configured in `config/settings.toml`. Copy `.env.example` to `.env` only to change the endpoint or configure credentials; `.env` is ignored by Git. Open-Meteo limits the public API and its terms restrict it to non-commercial use. For commercial deployment, configure the appropriate Open-Meteo customer endpoint and `OPEN_METEO_API_KEY`; do not assume the public endpoint is permitted. Open-Meteo requires CC BY 4.0 attribution. See the [Historical Weather API documentation](https://open-meteo.com/en/docs/historical-weather-api), [terms](https://open-meteo.com/en/terms), and [pricing/access plans](https://open-meteo.com/en/pricing).

Dates beyond the archive publication window are labelled unavailable and remain missing rather than becoming zero. The source panel reports the latest successfully cached observation date and attribution.
## Where data lives

`data\store\vegetation\<grid_version>\<product_hash>\<cell_id>\<year>\<month>.zarr` (on-demand cell products) Â· `data\database\terrapulse.sqlite` (month status, runs, analyses) Â· `data\analyses\<id>\` (results, ZIPs) Â· `data\logs\terrapulse.log`. Source imagery itself is streamed and not kept. `.\scripts\inspect.ps1` shows sizes and recent runs. Saved analyses are historical outputs; delete them only if you no longer need those results; deleting `data\store\vegetation` clears the on-demand raster cache.

## Google Earth Engine setup

In config/settings.toml, select the GEE provider and set data_source.gee_project_id to your registered Cloud project ID. Authenticate the API and worker with ADC or a protected service-account credential. GEE generates monthly pixel-level metrics for missing grid windows; TerraPulse validates the GeoTIFF and caches the results in Zarr. See docs/india-grid-queue.md for processing and cache details. Live GEE products still need validation with the configured project.

## Verification (what was and was not run)

| Area                                                                                                                                                            | Status                                                                                                                                                  |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend test suite | **78 passed, 0 failed**; synthetic/mocked tests only, no live provider calls were made |
| Frontend tests, TypeScript and production build | **44 frontend tests pass**; typecheck and production build pass |
| Full-size compute (4911 x 4492 px)                                                                                                                              | Measured with synthetic local scenes: 22 s/month (6 days, 3 workers), 2.9 GB peak RAM, whole-region 1-year analysis 11 s, 10x10 km 0.6 s                |
| **Real Sentinel-2 download**                                                                                                                              | **NOT tested** (no network route to the catalogue here). Asset names and scale/offset metadata are assumptions: run `run-smoke.ps1 -Real` first |
| **Map drawing/limits in a real browser, the new UI layout**                                                                                               | **NOT tested** (no browser here): `docs\manual-test-checklist.md`                                                                               |
| Windows PowerShell scripts, Task Scheduler | The test script hit a Windows temp-directory ACL; suites passed with a workspace-local temp path. Startup and scheduler scripts not tested. |
| Not implemented                                                                                                                                                 | threshold-sensitivity comparison, administrative boundary picker, vertex editing of a drawn area, authentication, live GEE product validation                          |
