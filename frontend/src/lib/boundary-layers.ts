import { BOUNDARY_HIGHLIGHT, BOUNDARY_LEVELS, BOUNDARY_OUTLINE, BOUNDARY_STYLES, DASH_ARRAYS, WIDTH_ZOOM_STOPS } from "../boundaryStyles";

export interface BoundaryTileLayer {
  id: string;
  fields: string[];
  key_fields: string[];
  min_zoom: number;
  max_zoom: number;
}

export interface BoundaryTileManifest {
  version: string;
  url: string;
  /** Sub-district names for village popups (archives whose villages carry parent_tp_id). */
  parent_names_url?: string;
  layers: BoundaryTileLayer[];
}

export const BOUNDARY_SOURCE_ID = "administrative-boundaries";
// Draw finer boundaries first so coarser outlines stay on top.
export const BOUNDARY_RENDER_ORDER = [...BOUNDARY_LEVELS].reverse();

/** Line width by zoom, thicker when hovered or selected; `extra` widens it (for the outline) by the same zoom scale. */
function zoomWidth(width: number, extra = 0): any {
  const at = (scale: number) => [
    "case",
    ["boolean", ["feature-state", "selected"], false], (width * 1.8 + extra) * scale,
    ["boolean", ["feature-state", "hover"], false], (width * 1.4 + extra) * scale,
    (width + extra) * scale,
  ];
  if (WIDTH_ZOOM_STOPS.length < 2) return at(WIDTH_ZOOM_STOPS[0]?.[1] ?? 1);
  return ["interpolate", ["linear"], ["zoom"], ...WIDTH_ZOOM_STOPS.flatMap(([zoom, scale]) => [zoom, at(scale)])];
}

/** Style zoom range for a layer. A layer whose tiles end before the archive's deepest zoom is
 * hidden beyond its last tile zoom; a layer that reaches it has no finer tiles to come, so it
 * gets no maxzoom and MapLibre overzooms its deepest tiles at every higher map zoom. */
function zoomRange(layer: BoundaryTileLayer, archiveMaxZoom: number): { minzoom: number; maxzoom?: number } {
  return layer.max_zoom >= archiveMaxZoom
    ? { minzoom: layer.min_zoom }
    : { minzoom: layer.min_zoom, maxzoom: layer.max_zoom + 1 };
}

export function boundaryLayers(manifest: BoundaryTileManifest) {
  // The manifest layers mirror the archive, so their deepest zoom is the archive's max zoom.
  const archiveMaxZoom = Math.max(...manifest.layers.map(layer => layer.max_zoom));
  const ordered = manifest.layers
    .filter(layer => layer.id in BOUNDARY_STYLES)
    .sort((a, b) => BOUNDARY_RENDER_ORDER.indexOf(a.id) - BOUNDARY_RENDER_ORDER.indexOf(b.id));
  // Transparent fills make the whole shape clickable; they are bottom-most so lines draw above.
  const fills = ordered.map(layer => ({
    id: `admin-fill-${layer.id}`,
    type: "fill" as const,
    source: BOUNDARY_SOURCE_ID,
    "source-layer": layer.id,
    ...zoomRange(layer, archiveMaxZoom),
    paint: {
      "fill-color": BOUNDARY_HIGHLIGHT,
      "fill-opacity": [
        "case",
        ["boolean", ["feature-state", "selected"], false], 0.18,
        ["boolean", ["feature-state", "hover"], false], 0.1,
        0,
      ] as any,
    },
  }));
  // Solid light outlines go under all boundary lines, so a coarse outline never hides a finer line.
  const outlines = BOUNDARY_OUTLINE.opacity > 0 ? ordered.map(layer => ({
    id: `admin-outline-${layer.id}`,
    type: "line" as const,
    source: BOUNDARY_SOURCE_ID,
    "source-layer": layer.id,
    ...zoomRange(layer, archiveMaxZoom),
    layout: { "line-cap": "round" as const, "line-join": "round" as const },
    paint: {
      "line-color": BOUNDARY_OUTLINE.color,
      "line-opacity": BOUNDARY_OUTLINE.opacity,
      "line-width": zoomWidth(BOUNDARY_STYLES[layer.id].width, BOUNDARY_OUTLINE.width),
    },
  })) : [];
  const lines = ordered.map(layer => {
    const style = BOUNDARY_STYLES[layer.id];
    return {
      id: `admin-${layer.id}`,
      type: "line" as const,
      source: BOUNDARY_SOURCE_ID,
      "source-layer": layer.id,
      ...zoomRange(layer, archiveMaxZoom),
      layout: { "line-cap": "butt" as const, "line-join": "round" as const },
      paint: {
        "line-color": [
          "case",
          ["boolean", ["feature-state", "selected"], false], BOUNDARY_HIGHLIGHT,
          ["boolean", ["feature-state", "hover"], false], BOUNDARY_HIGHLIGHT,
          style.color,
        ] as any,
        "line-opacity": style.opacity,
        "line-width": zoomWidth(style.width),
        ...(style.lineType === "solid" ? {} : { "line-dasharray": DASH_ARRAYS[style.lineType] }),
      },
    };
  });
  return [...fills, ...outlines, ...lines];
}
