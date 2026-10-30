# Troubleshooting
| Symptom | Cause / fix |
|---|---|
| `settings.toml: ...` error at start | The message names the key. Fix `config\settings.toml` and retry. |
| "No data yet" chip / "Run bootstrap" | Run `scripts\bootstrap.ps1` (try `-Years 2024` first). |
| "stored data was built with different ... settings" | You changed a **[STORE]** setting. Revert it, or `scripts\bootstrap.ps1 -Rebuild -Yes` (deletes the downloaded data). |
| Bootstrap stops: "N months failed in a row" | Network/proxy/firewall or the catalogue is down. Test `curl https://earth-search.aws.element84.com/v1`; then rerun (finished months are kept). |
| Months show `failed` | Details in the month's `warnings` (metadata.json / `data\logs\terrapulse.log`). The next update retries them. |
| Every scene skipped with "refusing to guess" | The catalogue items lack `raster:bands` scale/offset: layout differs from the assumption; paste one item JSON and adjust `scene_from_item`. |
| Months show "Cloud-masked" | Imagery existed but every pixel failed the SCL mask. Not an error; nothing is invented. |
| Out of memory | Lower `processing.workers` (1 on 8 GB). |
| Very slow first download | Expected for 10 m over 50 km. Measure one year, multiply; use `workers = 3-4` on a 16 GB PC; or raise `grid.pixel_size` (then `-Rebuild`). |
| `CRSError: The EPSG code is unknown` | Another program (PostgreSQL/PostGIS, QGIS) set a global `PROJ_LIB`/`PROJ_DATA`. TerraPulse ignores it in-process and the scripts clear it. |
| `pip install` fails | Pinned wheels exist for Windows on Python 3.12 and 3.14 (checked on PyPI); use one of those 64-bit versions. |
| `running scripts is disabled` | `Set-ExecutionPolicy -Scope Process Bypass` in that window. |
| Frontend: "Backend not reachable" | Start `scripts\start-backend.ps1`; port/host come from `[server]` in settings (Vite proxies `/api` to port 8000 - change `frontend\vite.config.ts` if you change the port). |
| Blank basemap | Offline or provider blocked; switch basemap. Analyses still work. |
| Analysis says "years not downloaded" | Those years are not in the store yet: run bootstrap for them. |
| Disk filling | `scripts\inspect.ps1`; remove `data\analyses\*` only if you no longer need those historical results. |
| Task Scheduler job did nothing | `Get-ScheduledTaskInfo TerraPulseUpdate`; run `scripts\update.ps1` by hand; read `data\logs\terrapulse.log`. |
