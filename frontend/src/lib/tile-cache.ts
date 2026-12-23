import type { AddProtocolAction, ExpiryData } from "maplibre-gl";

// pmtiles:// tile requests end in /{z}/{x}/{y}; the archive's TileJSON request does not.
const TILE_URL = /\/\d+\/\d+\/\d+$/;

type Entry = ExpiryData & { data: Uint8Array };

/**
 * Wraps a MapLibre protocol handler with a small in-memory LRU of finished tile responses.
 *
 * Past an archive's deepest zoom MapLibre overzooms, and requests the same deepest-zoom tile
 * again for every higher zoom it is shown at. The browser does not reliably cache the byte-range
 * responses PMTiles uses, so without this each repeat is a new download.
 * Only completed tile responses are cached (never errors or aborted requests), and callers always
 * get their own copy, because MapLibre may transfer the buffer to a worker.
 */
export function cachedTileProtocol(inner: AddProtocolAction, maxBytes = 32 * 1024 * 1024) {
  const entries = new Map<string, Entry>();
  let bytes = 0;

  const handler: AddProtocolAction = async (params, abortController) => {
    if (!TILE_URL.test(params.url)) return inner(params, abortController);
    const hit = entries.get(params.url);
    if (hit) {
      entries.delete(params.url);
      entries.set(params.url, hit); // most recently used last
      return { data: hit.data.slice(), cacheControl: hit.cacheControl, expires: hit.expires };
    }
    const response = await inner(params, abortController);
    const raw = response.data;
    const data = raw instanceof Uint8Array ? raw : raw instanceof ArrayBuffer ? new Uint8Array(raw) : null;
    if (data && data.byteLength <= maxBytes) {
      entries.set(params.url, { data: data.slice(), cacheControl: response.cacheControl, expires: response.expires });
      bytes += data.byteLength;
      for (const [url, entry] of entries) {
        if (bytes <= maxBytes) break;
        entries.delete(url);
        bytes -= entry.data.byteLength;
      }
    }
    return response;
  };

  // defineProperties keeps these live (Object.assign would copy the getters' values once).
  return Object.defineProperties(handler, {
    size: { get: () => entries.size },
    bytes: { get: () => bytes },
  }) as AddProtocolAction & { readonly size: number; readonly bytes: number };
}
