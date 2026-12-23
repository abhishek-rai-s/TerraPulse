# Administrative boundary tiles

TerraPulse can render administrative boundaries from a versioned PMTiles vector archive. The original GeoPackages in `data/Shapefiles` remain the source of truth and are never modified. When no archive has been built, the map shows a message asking you to run `.\scripts\update-boundary-tiles.ps1 all`.

## Building the archive

Run from the repository root:

```powershell
.\scripts\update-boundary-tiles.ps1 all
.\scripts\update-boundary-tiles.ps1 villages
.\scripts\update-boundary-tiles.ps1 states districts
```

Name the layers to update (`country`, `states`, `districts`, `subdistricts`, `villages`, or `all`); `INDIA_*.gpkg` file names also work. With no names it prints usage and does nothing. Layers you don't name keep their previously built tiles; a layer that was never built and isn't named is left out of the archive. The script merges the layers into one versioned archive, verifies it and activates it. It installs any missing Python packages (`geopandas`, `pyogrio`, `pyarrow`, `pmtiles`) and needs no other tools.

After changing a source file, run it again for that layer. Each layer is cached in `data/boundaries/cache` under a key that covers its source file and every setting that changes its tiles (fields, zooms, GDAL writer options, GDAL version, generator version, and for villages the sub-district source used to find their parents). An unchanged named layer is reused and the run finishes in seconds. Add `-Force` to rebuild the named layers anyway. The village layer is large, so its first build takes hours. Hard-refresh the browser afterwards.

Nothing is deleted by default: every archive, manifest and layer cache stays for rollback. Add `-Prune` to a production build to delete all but the two newest archives (and their names files and manifests) and older layer caches.

### Test builds

`-State "<name as in INDIA_STATES.gpkg>"` or `-Bbox "min_lon,min_lat,max_lon,max_lat"` builds only the features that intersect that area:

```powershell
.\scripts\update-boundary-tiles.ps1 all -State "West Bengal"
.\scripts\update-boundary-tiles.ps1 villages subdistricts -Bbox "87.0,22.0,88.0,23.0"
```

Test builds write everything (archive, names file, manifests, layer cache) under `data/boundaries/test-builds/<area>/`. They never change the app's active manifest or the production caches, and `-Prune` is refused for them.

## Layers

| Layer | Source | Zooms | Attributes in the tiles |
|---|---|---|---|
| `country` | INDIA_COUNTRY.gpkg | 0–9 | `id`, `country_name`, full-extent `bbox_*`, `tp_id` |
| `states` | INDIA_STATES.gpkg | 0–9 | `id`, `stcode`, `state_name`, `bbox_*`, `tp_id` |
| `districts` | INDIA_DISTRICTS.gpkg | 6–11 | `id`, `stcode`, `dtcode`, `district_name`, `state_name`, `bbox_*`, `tp_id` |
| `subdistricts` | INDIA_SUB_DISTRICTS.gpkg | 8–13 | `id`, codes, `subdistrict_name`, `district_name`, `state_name`, `bbox_*`, `tp_id` |
| `villages` | INDIA_VILLAGES.gpkg | 10–13 | `town_village_name`, `parent_tp_id`, `tp_id` |

Zooms are tile (MapLibre) zooms; the app's Leaflet zoom is one higher. A layer whose tiles reach the archive's deepest zoom (villages and sub-districts) keeps showing beyond it: MapLibre overzooms its z13 tiles at every higher map zoom, so villages stay visible and clickable up to the map's maximum zoom. Layers that end earlier (country, states, districts) are hidden past their last zoom, as before.

`tp_id` is each feature's unique key (the source `id`); the map uses it for hover and selection. The village source must have a unique, non-null `id` and a `village` name; its other columns are not used.

Village Census codes do not match the sub-district codes, so each village's sub-district is found spatially: the sub-district containing the village's representative point, or the nearest one. Its `tp_id` is stored as the village's `parent_tp_id`. The sub-district, district and state names for popups are written once per archive to `data/boundaries/tiles/<version>.parents.json` instead of being repeated on every village, and the map loads that file once when boundaries are switched on.

Geometry is simplified per zoom by GDAL's PMTiles writer: `SIMPLIFICATION=2` tile units at every zoom except each layer's deepest, which uses `SIMPLIFICATION_MAX_ZOOM=1` (both are tolerances in tile units of a 4096-unit tile, not zoom levels). Tiles larger than `MAX_SIZE` (1 MB) get reduced precision or dropped features, so a full build should be checked for missing villages.

Symbology (colour, width in px, opacity, solid/dot/dash line type) is defined once in `frontend/src/boundaryStyles.ts`; the map layers and the legend both read it, and changing it needs no tile rebuild.

## Archive layout

The build produces these files (they can also be supplied from elsewhere):

* `data/boundaries/tiles/<version>.pmtiles`
* `data/boundaries/tiles/<version>.parents.json` (when the archive has villages)
* `data/boundaries/manifests/<version>.json`
* `data/boundaries/manifest.json` (active version)

The manifest lists the version, the archive file name, the names file (`parent_names`, if any) and the vector layers (`id`, `min_zoom`, `max_zoom`, `fields`, `key_fields`). Layer ids are `country`, `states`, `districts`, `subdistricts` and `villages`; each feature carries a unique `tp_id`. Keep old versioned archives available while clients may still have the prior manifest cached.

## Serving

The API serves the active manifest at `/api/boundaries/tiles/manifest`, and the versioned archive and names file at the URLs in it (`url`, `parent_names_url`). Manifest responses are revalidated; versioned archive and names responses are immutable and the archive supports HTTP byte ranges for PMTiles clients. A byte-range request should return HTTP `206 Partial Content`. Never gzip or zip a `.pmtiles` file (or let a proxy compress its responses): range requests would break.

When zoomed past an archive's deepest zoom, MapLibre requests the same deepest-zoom tiles again for every higher zoom, and browsers do not reliably cache byte-range responses. The map therefore keeps recently loaded tiles in a small in-memory cache (32 MB) so repeats are not downloaded again.

The map uses the tile layer’s attributes for hover highlighting and click popups. A missing, malformed or unreadable archive or names file is reported as an error. Archives built before the names file existed carry the names on each village and still work.

## Production serving

### What to deploy

Only the active set (about 0.47 GB): run `python scripts/boundary_deploy_set.py --out <folder>` and copy `<folder>/boundaries` to the server's `DATA_DIR/boundaries`. It holds `manifest.json`, `manifests/<version>.json`, `tiles/<version>.pmtiles` and `tiles/<version>.parents.json`, verified by hash and by the app's own manifest checks. Add `--rollback <version>` to include one older set; `--dry-run` lists the files. Caches, test builds, `.partial` files and other archives are never included. The admin GeoPackages in `data/Shapefiles` are a separate copy: the backend still reads them for AOI and report names.

### nginx in front of the backend (proposal)

nginx serves the versioned files straight from the data volume (sendfile, native byte ranges, HTTP/2) and proxies everything else, including the manifest, to uvicorn. Byte ranges need no configuration in nginx: static files answer `Range` with `206` (or `416`) by default.

```nginx
server {
    listen 443 ssl;
    http2 on;                                   # nginx >= 1.25.1 (older: "listen 443 ssl http2;")
    server_name api.example.org;
    # ssl_certificate / ssl_certificate_key ...

    # Versioned archives: immutable, byte ranges, NEVER compressed (gzip would break ranges
    # and turn the ETag weak, which the PMTiles client ignores).
    location ~ "^/api/boundaries/tiles/(india-admin-[0-9a-f]{16})\.pmtiles$" {
        alias /data/boundaries/tiles/$1.pmtiles;
        default_type application/vnd.pmtiles;
        gzip off;
        etag on;
        add_header Cache-Control "public, max-age=31536000, immutable" always;
        # Only if the archive is fetched cross-origin (see below):
        # add_header Access-Control-Allow-Origin "https://app.example.org" always;
        # add_header Access-Control-Expose-Headers "Content-Range, ETag" always;
    }

    # Versioned sub-district names: immutable, small, compressible.
    location ~ "^/api/boundaries/tiles/(india-admin-[0-9a-f]{16})\.parents\.json$" {
        alias /data/boundaries/tiles/$1.parents.json;
        default_type application/json;
        gzip on;
        gzip_types application/json;
        add_header Cache-Control "public, max-age=31536000, immutable" always;
    }

    # Everything else, including /api/boundaries/tiles/manifest (the backend sends
    # Cache-Control: no-cache, so clients revalidate it and pick up new versions).
    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }
}
```

Check after deploying: `curl -sI -H "Range: bytes=0-16383" https://api.example.org/api/boundaries/tiles/<version>.pmtiles` must return `206`, `Content-Range: bytes 0-16383/<size>`, `Content-Length: 16384`, `Accept-Ranges: bytes`, a strong `ETag`, and no `Content-Encoding`.

### Same origin or direct

With the Vercel rewrite in [deployment-plan.md](deployment-plan.md) (`/api/*` proxied to the backend), the archive is fetched through Vercel. That needs no CORS, but every tile request takes an extra hop, and Vercel must pass `Range` and the `206`/`Content-Range`/`ETag` headers through unchanged. Test that first. If it doesn't, or the extra hop is slow, serve the archive and names file directly from `api.<domain>` or a CDN. That needs a small backend change: an absolute base URL for `url` and `parent_names_url` in the manifest (the map already resolves both with `new URL(...)`), plus the two commented CORS headers above. The PMTiles client reads `Content-Range` and `ETag`, which browsers hide cross-origin unless they are exposed. A single `Range: bytes=a-b` is a CORS-safelisted header, so no preflight is needed.

A CDN in front works the same way: cache the archive with byte-range support (immutable, keyed by the versioned URL), never transform or compress it, and keep the manifest uncached (`no-cache`). Check your CDN's maximum cacheable file size against the archive (0.47 GB).

## Roll back

Copy a saved manifest from `data/boundaries/manifests/<version>.json` over `data/boundaries/manifest.json`. Its archive (and names file, if it lists one) must still exist in `data/boundaries/tiles`. The current frontend works with older archives too; to roll back the frontend as well, redeploy the previous frontend build.
