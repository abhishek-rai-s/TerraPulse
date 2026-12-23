import { describe, expect, it, vi } from "vitest";
import { cachedTileProtocol } from "./lib/tile-cache";

const ARCHIVE = "pmtiles://http://127.0.0.1/api/boundaries/tiles/india-admin-0123456789abcdef.pmtiles";
const params = (url: string) => ({ url, type: "arrayBuffer" as const });

function fakeInner(size = 4) {
  return vi.fn(async (p: { url: string }) => {
    if (!/\/\d+\/\d+\/\d+$/.test(p.url)) return { data: { tilejson: "3.0.0" } };
    return { data: new Uint8Array(size).fill(p.url.length % 251), cacheControl: "immutable", expires: undefined };
  });
}

describe("cachedTileProtocol", () => {
  it("downloads a repeated tile once and hands out independent copies", async () => {
    const inner = fakeInner();
    const handler = cachedTileProtocol(inner as any);
    const a = await handler(params(`${ARCHIVE}/13/6087/3572`), new AbortController());
    const b = await handler(params(`${ARCHIVE}/13/6087/3572`), new AbortController());
    expect(inner).toHaveBeenCalledTimes(1);
    expect(b.data).toEqual(a.data);
    expect(b.data).not.toBe(a.data);
    expect(b.cacheControl).toBe("immutable");
    (b.data as Uint8Array).fill(0); // a caller mutating (or transferring) its copy must not affect the cache
    const c = await handler(params(`${ARCHIVE}/13/6087/3572`), new AbortController());
    expect(c.data).toEqual(a.data);
  });

  it("passes the archive's TileJSON request through uncached", async () => {
    const inner = fakeInner();
    const handler = cachedTileProtocol(inner as any);
    await handler(params(ARCHIVE), new AbortController());
    await handler(params(ARCHIVE), new AbortController());
    expect(inner).toHaveBeenCalledTimes(2);
    expect(handler.size).toBe(0);
  });

  it("does not cache failed or aborted requests", async () => {
    const inner = vi.fn()
      .mockRejectedValueOnce(new Error("AbortError"))
      .mockResolvedValueOnce({ data: new Uint8Array([1, 2, 3]) });
    const handler = cachedTileProtocol(inner as any);
    await expect(handler(params(`${ARCHIVE}/13/1/1`), new AbortController())).rejects.toThrow("AbortError");
    expect(handler.size).toBe(0);
    const ok = await handler(params(`${ARCHIVE}/13/1/1`), new AbortController());
    expect(ok.data).toEqual(new Uint8Array([1, 2, 3]));
    expect(inner).toHaveBeenCalledTimes(2);
  });

  it("evicts the least recently used tiles beyond its byte budget", async () => {
    const inner = fakeInner(10);
    const handler = cachedTileProtocol(inner as any, 25); // room for two 10-byte tiles
    const get = (y: number) => handler(params(`${ARCHIVE}/13/1/${y}`), new AbortController());
    await get(1); await get(2);
    await get(1);            // 1 becomes most recent
    await get(3);            // evicts 2
    expect(handler.size).toBe(2);
    expect(handler.bytes).toBe(20);
    inner.mockClear();
    await get(1); await get(3);
    expect(inner).not.toHaveBeenCalled();
    await get(2);
    expect(inner).toHaveBeenCalledTimes(1);
  });
});
