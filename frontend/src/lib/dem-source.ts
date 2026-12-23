/** Describes the elevation model behind a terrain result (hybrid GEM-15 + Copernicus DEM, or GEM-15 only),
 *  with in-text citations for the gap filling and terrain methods. */
import { LITERATURE } from "./references";

export type DemComposition = { gem15_pct: number; copernicus_pct: number; interpolation_pct: number; nodata_pct: number };
export type DemMetadata = {
  dem_source?: "hybrid" | "gem15";
  dem_version?: string;
  processing_version?: string;
  primary_source?: string;
  secondary_source?: string;
  composition?: DemComposition | null;
  flags?: string[];
  copernicus_items?: string[];
};

export type DemShare = { key: keyof DemComposition; label: string; pct: number };

const SHARE_LABELS: [keyof DemComposition, string][] = [
  ["gem15_pct", "GEM-15 DTM"],
  ["copernicus_pct", "Corrected Copernicus GLO-30"],
  ["interpolation_pct", "Residual interpolation"],
  ["nodata_pct", "NoData"],
];

/** The DEM metadata of a saved terrain result, or null for results saved before the hybrid DEM. */
export function demMetadata(source: unknown): DemMetadata | null {
  const dem = (source as { dem?: DemMetadata } | null | undefined)?.dem;
  return dem && typeof dem === "object" ? dem : null;
}

export function isHybrid(dem: DemMetadata | null): boolean {
  return dem?.dem_source === "hybrid" && !!dem.composition;
}

/** Shares of the AOI by elevation source, largest first, leaving out empty ones. */
export function demShares(dem: DemMetadata | null): DemShare[] {
  const composition = dem?.composition;
  if (!composition) return [];
  return SHARE_LABELS
    .map(([key, label]) => ({ key, label, pct: Number(composition[key]) }))
    .filter(share => Number.isFinite(share.pct) && share.pct > 0)
    .sort((a, b) => b.pct - a.pct);
}

export function formatShare(pct: number): string {
  return pct > 0 && pct < 0.1 ? "<0.1%" : `${pct.toFixed(1)}%`;
}

/** One sentence naming the DEM, for a source note or a report data note. */
export function demSentence(dem: DemMetadata | null): string {
  if (!isHybrid(dem)) return "Terrain derivatives are computed from the 15 m Google GEM-15 DTM.";
  const composition = dem!.composition!;
  const filled = composition.copernicus_pct + composition.interpolation_pct;
  if (filled <= 0) {
    return "Terrain derivatives are computed from the TerraPulse hybrid DEM; GEM-15 covers the whole AOI, so no gap filling was needed.";
  }
  return `Terrain derivatives are computed from the TerraPulse hybrid DEM: the 15 m Google GEM-15 DTM, with its gaps `
    + `(${formatShare(filled)} of the AOI) filled from Copernicus GLO-30 corrected by the GEM-15 − Copernicus elevation difference `
    + `(${VOID_FILL_CITATION}) and then by short-range interpolation. `
    + "Filled areas carry 30 m source detail, and Copernicus is a surface model, so buildings and tree cover can remain in them.";
}

/** Short in-text citation for the gap filling (wording agreed for the dashboard and report). */
export const VOID_FILL_CITATION = `a modified delta surface fill after ${LITERATURE.grohman2006.cite}, with distance-aware `
  + `interpolation informed by ${LITERATURE.tao2024.cite}`;

/** "Hybrid DEM Generation – Methodology": shown in the terrain panel and in report Annex B. */
export const HYBRID_DEM_METHOD = {
  title: "Hybrid DEM generation – methodology",
  objective: "GEM-15 contains NoData gaps, particularly over water bodies, which limits its use for continuous terrain and "
    + "hydrological analysis. To address this, TerraPulse integrates Copernicus GLO-30 to fill missing elevation values "
    + "while preserving valid GEM-15 data.",
  basis: [
    { id: "grohman2006" as const, cite: LITERATURE.grohman2006.cite, label: "Delta Surface Fill",
      text: "Introduced the concept of correcting a secondary DEM using elevation differences between overlapping areas "
        + "before using it to fill gaps in the primary DEM." },
    { id: "tao2024" as const, cite: LITERATURE.tao2024.cite, label: "Raster Distance Transform",
      text: "Demonstrated how distance-transform-based spatial adaptation can improve DEM void filling and reduce abrupt "
        + "transitions between datasets." },
  ],
  steps: [
    "GEM-15 is used as the primary DEM and Copernicus GLO-30 as the auxiliary DEM.",
    "Elevation differences are calculated over their common valid area.",
    "Missing differences are estimated using multi-scale Gaussian interpolation (300 m, 1,000 m and 3,000 m).",
    "A raster distance transform guides the selection of the interpolation scale based on proximity to valid GEM-15 observations.",
    "The estimated elevation differences are applied to Copernicus GLO-30, and the corrected elevations fill only the NoData gaps in GEM-15.",
    "Small residual gaps are locally interpolated where sufficient neighbouring elevation data are available.",
  ],
  output: "A continuous Hybrid DEM that retains valid GEM-15 elevations and uses elevation-corrected Copernicus data to fill "
    + "missing areas. This provides a consistent elevation input for subsequent terrain and hydrological analysis.",
  note: `TerraPulse uses a modified Delta Surface Fill approach inspired by ${LITERATURE.grohman2006.cite.replace(", ", " (")}), `
    + `with distance-aware interpolation conceptually informed by ${LITERATURE.tao2024.cite.replace(", ", " (")}). `
    + "It does not reproduce either paper's method exactly.",
};

/** One sentence citing the terrain-derivative methods (slope, depression filling, flow routing, TWI). */
export const TERRAIN_METHODS_SENTENCE = `Slope uses Horn's 3×3 method (${LITERATURE.horn1981.cite}); depressions are filled with `
  + `priority-flood (${LITERATURE.barnes2014.cite}) before D8 flow routing (${LITERATURE.ocallaghan1984.cite}); `
  + `TWI is ln(a / tan β), with a the specific contributing area and β the slope (${LITERATURE.beven1979.cite}).`;

const METHOD_IDS = ["horn1981", "barnes2014", "ocallaghan1984", "beven1979"] as const;
const VOID_FILL_IDS = ["grohman2006", "tao2024"] as const;

/** Literature a terrain result cites: the void-filling papers only when the hybrid DEM was used. */
export function terrainLiterature(dem: DemMetadata | null): { key: string; text: string; url?: string }[] {
  const ids = [...(isHybrid(dem) ? VOID_FILL_IDS : []), ...METHOD_IDS];
  return ids.map(key => {
    const ref = LITERATURE[key] as { text: string; url?: string };
    return { key, text: ref.text, url: ref.url };
  });
}
