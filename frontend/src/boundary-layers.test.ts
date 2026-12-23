import { describe, expect, it } from "vitest";
import { boundaryLayers, type BoundaryTileManifest } from "./lib/boundary-layers";

const layer = (id: string, min_zoom: number, max_zoom: number) => ({ id, min_zoom, max_zoom, fields: [], key_fields: ["id"] });

function manifest(villagesMax: number, subdistrictsMax: number): BoundaryTileManifest {
  return {
    version: "india-admin-0123456789abcdef",
    url: "/api/boundaries/tiles/india-admin-0123456789abcdef.pmtiles",
    layers: [
      layer("country", 0, 9), layer("states", 0, 9), layer("districts", 6, 11),
      layer("subdistricts", 8, subdistrictsMax), layer("villages", 10, villagesMax),
    ],
  };
}

function zooms(m: BoundaryTileManifest) {
  return Object.fromEntries(boundaryLayers(m).map(l => [l.id, { minzoom: l.minzoom, maxzoom: (l as { maxzoom?: number }).maxzoom }]));
}

describe("boundary style zoom ranges", () => {
  it("overzooms every layer that reaches the archive's max zoom, on fill and line layers", () => {
    const z = zooms(manifest(12, 12));
    for (const id of ["villages", "subdistricts"]) {
      expect(z[`admin-${id}`].maxzoom).toBeUndefined();
      expect(z[`admin-fill-${id}`].maxzoom).toBeUndefined();
    }
    expect(z["admin-villages"].minzoom).toBe(10);
    expect(z["admin-fill-subdistricts"].minzoom).toBe(8);
  });

  it("keeps the existing cut-off for layers that end before the archive's max zoom", () => {
    const z = zooms(manifest(12, 12));
    expect(z["admin-districts"]).toEqual({ minzoom: 6, maxzoom: 12 });
    expect(z["admin-fill-districts"]).toEqual({ minzoom: 6, maxzoom: 12 });
    expect(z["admin-states"]).toEqual({ minzoom: 0, maxzoom: 10 });
    expect(z["admin-country"]).toEqual({ minzoom: 0, maxzoom: 10 });
  });

  it("decides from the zooms, not the layer names", () => {
    const z = zooms(manifest(15, 13)); // the pre-trim archive
    expect(z["admin-villages"].maxzoom).toBeUndefined();
    expect(z["admin-subdistricts"]).toEqual({ minzoom: 8, maxzoom: 14 });
    expect(z["admin-fill-subdistricts"]).toEqual({ minzoom: 8, maxzoom: 14 });
  });
});
