import { describe, expect, it } from "vitest";
import { HYBRID_DEM_METHOD, TERRAIN_METHODS_SENTENCE, demMetadata, demSentence, demShares, formatShare, isHybrid, terrainLiterature } from "./lib/dem-source";

const hybridSource = {
  dataset: "TerraPulse Hybrid DEM",
  dem: {
    dem_source: "hybrid",
    dem_version: "hybrid-dem-v1-abc123",
    composition: { gem15_pct: 93.4, copernicus_pct: 6.5, interpolation_pct: 0.05, nodata_pct: 0 },
    flags: [],
  },
};

describe("hybrid DEM source description", () => {
  it("lists non-empty source shares, largest first", () => {
    const dem = demMetadata(hybridSource);
    expect(isHybrid(dem)).toBe(true);
    expect(demShares(dem).map(share => [share.label, formatShare(share.pct)])).toEqual([
      ["GEM-15 DTM", "93.4%"],
      ["Corrected Copernicus GLO-30", "6.5%"],
      ["Residual interpolation", "<0.1%"],
    ]);
  });

  it("names the filled share and its limits", () => {
    const sentence = demSentence(demMetadata(hybridSource));
    expect(sentence).not.toContain("hybrid-dem-v1-abc123");
    expect(sentence).toContain("6.5% of the AOI");
    expect(sentence).toContain("30 m");
    expect(sentence).toContain("modified delta surface fill after Grohman et al., 2006");
    expect(sentence).toContain("informed by Tao et al., 2024");
    expect(sentence).not.toContain("Luedeling");
  });

  it("cites every terrain method and lists the void-filling papers only for hybrid results", () => {
    for (const cite of ["Horn, 1981", "Barnes et al., 2014", "O'Callaghan and Mark, 1984", "Beven and Kirkby, 1979"]) {
      expect(TERRAIN_METHODS_SENTENCE).toContain(cite);
    }
    const hybrid = terrainLiterature(demMetadata(hybridSource)).map(ref => ref.key);
    expect(hybrid).toEqual(["grohman2006", "tao2024", "horn1981", "barnes2014", "ocallaghan1984", "beven1979"]);
    expect(terrainLiterature(null).map(ref => ref.key)).not.toContain("tao2024");
    expect(terrainLiterature(demMetadata(hybridSource)).find(ref => ref.key === "tao2024")?.url)
      .toBe("https://doi.org/10.1109/LGRS.2024.3431084");
  });

  it("falls back to GEM-15 wording for results saved before the hybrid DEM", () => {
    const dem = demMetadata({ dataset: "GEM-15", vertical_datum: "EGM96 (EPSG:5773)" });
    expect(dem).toBeNull();
    expect(isHybrid(dem)).toBe(false);
    expect(demShares(dem)).toEqual([]);
    expect(demSentence(dem)).toBe("Terrain derivatives are computed from the 15 m Google GEM-15 DTM.");
  });

  it("states the methodology with both papers and its six implementation steps", () => {
    expect(HYBRID_DEM_METHOD.basis.map(item => item.cite)).toEqual(["Grohman et al., 2006", "Tao et al., 2024"]);
    expect(HYBRID_DEM_METHOD.steps).toHaveLength(6);
    expect(HYBRID_DEM_METHOD.note).toBe("TerraPulse uses a modified Delta Surface Fill approach inspired by Grohman et al. (2006), "
      + "with distance-aware interpolation conceptually informed by Tao et al. (2024). It does not reproduce either paper's method exactly.");
  });
});
