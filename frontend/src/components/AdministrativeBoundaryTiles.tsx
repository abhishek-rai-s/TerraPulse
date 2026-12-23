import { useEffect, useRef } from "react";
import * as L from "leaflet";
import { maplibreGL } from "@maplibre/maplibre-gl-leaflet";
import * as maplibregl from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import type { AddProtocolAction, ErrorEventType, MapGeoJSONFeature, StyleSpecification } from "maplibre-gl";
import { Protocol } from "pmtiles";
import { useMap } from "react-leaflet";
import { BOUNDARY_LEVELS } from "../boundaryStyles";
import {
  BOUNDARY_RENDER_ORDER as RENDER_ORDER,
  BOUNDARY_SOURCE_ID as SOURCE_ID,
  boundaryLayers,
  type BoundaryTileManifest,
} from "../lib/boundary-layers";
import { cachedTileProtocol } from "../lib/tile-cache";
import { parentLookup, withParentNames, type ParentLookup } from "../lib/boundary-parents";

export type { BoundaryTileManifest } from "../lib/boundary-layers";

const FEATURE_LAYERS = BOUNDARY_LEVELS;

maplibregl.setWorkerUrl(workerUrl);
const protocol = new Protocol();
// Overzoomed views re-request the archive's deepest tiles; serve repeats from memory.
maplibregl.addProtocol("pmtiles", cachedTileProtocol(protocol.tile as AddProtocolAction));

// Names shown on click, lowest level first, ending at State (Country shows only itself).
const NAME_FIELDS: Record<string, string[]> = {
  country: ["country_name"],
  states: ["state_name"],
  districts: ["district_name", "state_name"],
  subdistricts: ["subdistrict_name", "district_name", "state_name"],
  villages: ["town_village_name", "subdistrict_name", "district_name", "state_name"],
};

function popupContent(layerId: string, properties: Record<string, unknown>): HTMLElement {
  const content = document.createElement("div");
  content.className = "admin-boundary-popup";
  const names = (NAME_FIELDS[layerId] ?? []).map(field => properties[field]).filter(name => name != null && String(name).trim() !== "");
  names.forEach((name, index) => {
    const line = document.createElement(index === 0 ? "strong" : "div");
    line.textContent = String(name);
    content.appendChild(line);
  });
  return content;
}

function sameFeature(
  left: { sourceLayer: string; id: string | number } | null,
  right: { sourceLayer: string; id: string | number } | null,
): boolean {
  return left?.sourceLayer === right?.sourceLayer && left?.id === right?.id;
}

export default function AdministrativeBoundaryTiles({
  manifest,
  visible,
  interactive,
  onError,
}: {
  manifest: BoundaryTileManifest;
  visible: boolean;
  interactive: boolean;
  onError: (message: string) => void;
}) {
  const leafletMap = useMap();
  const interactiveRef = useRef(interactive);
  interactiveRef.current = interactive && visible;
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  const layerContainer = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (layerContainer.current) {
      layerContainer.current.style.visibility = visible ? "visible" : "hidden";
      layerContainer.current.style.pointerEvents = visible ? "" : "none";
    }
  }, [visible]);

  useEffect(() => {
    const sourceUrl = new URL(manifest.url, window.location.href).href;
    const style: StyleSpecification = {
      version: 8,
      sources: {
        [SOURCE_ID]: {
          type: "vector",
          url: `pmtiles://${sourceUrl}`,
          promoteId: Object.fromEntries(FEATURE_LAYERS.map(id => [id, "tp_id"])),
        },
      },
      layers: boundaryLayers(manifest) as StyleSpecification["layers"],
    };
    const layerOptions = { style, pane: "adminBoundaries", padding: 0, interactive: false };
    const leafletLayer = maplibreGL(layerOptions);
    leafletLayer.addTo(leafletMap);
    layerContainer.current = leafletLayer.getContainer();
    layerContainer.current.style.visibility = visible ? "visible" : "hidden";
    layerContainer.current.style.pointerEvents = visible ? "" : "none";
    const map = leafletLayer.getMaplibreMap();
    const fillIds = boundaryLayers(manifest).filter(layer => layer.type === "fill").map(layer => layer.id);
    let active = true;
    let frame = 0;
    let latestMove: L.LeafletMouseEvent | null = null;
    let hovered: { sourceLayer: string; id: string | number } | null = null;
    let selected: { sourceLayer: string; id: string | number } | null = null;
    // A Leaflet popup, not a MapLibre one: a MapLibre popup stays inside this layer's pane, under the AOI and other layers.
    let popup: L.Popup | null = null;
    // Newer archives keep village parent names in one small file; load it once per archive version.
    let parents: ParentLookup | null = null;
    const parentsReady: Promise<void> = manifest.parent_names_url
      ? fetch(new URL(manifest.parent_names_url, window.location.href).href)
        .then(response => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
        .then(file => { if (active) parents = parentLookup(file); })
        .catch(error => { if (active) onErrorRef.current(`Could not load sub-district names: ${error instanceof Error ? error.message : error}`); })
      : Promise.resolve();

    const setState = (
      feature: { sourceLayer: string; id: string | number } | null,
      state: "hover" | "selected",
      value: boolean,
    ) => {
      if (!feature) return;
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: feature.sourceLayer, id: feature.id },
        { [state]: value },
      );
    };
    const queryFeature = (event: L.LeafletMouseEvent): MapGeoJSONFeature | undefined => {
      const point = map.project([event.latlng.lng, event.latlng.lat]);
      // Prefer the finest administrative level under the pointer.
      return map.queryRenderedFeatures(point, { layers: fillIds })
        .sort((a, b) => RENDER_ORDER.indexOf(a.sourceLayer ?? "") - RENDER_ORDER.indexOf(b.sourceLayer ?? ""))[0];
    };
    const featureKey = (feature: MapGeoJSONFeature | undefined) => {
      if (!feature || feature.id == null || !feature.sourceLayer) return null;
      return { sourceLayer: feature.sourceLayer, id: feature.id };
    };
    const onMove = (event: L.LeafletMouseEvent) => {
      latestMove = event;
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        if (!active || !latestMove || !map.isStyleLoaded()) return;
        if (!interactiveRef.current) {
          clearHover();
          return;
        }
        const next = featureKey(queryFeature(latestMove));
        if (sameFeature(hovered, next)) return;
        setState(hovered, "hover", false);
        hovered = next;
        setState(hovered, "hover", true);
        leafletMap.getContainer().style.cursor = hovered ? "pointer" : "";
      });
    };
    const onClick = (event: L.LeafletMouseEvent) => {
      if (!interactiveRef.current || !map.isStyleLoaded()) return;
      const feature = queryFeature(event);
      const key = featureKey(feature);
      if (!feature || !key) return;
      popup?.remove();
      setState(selected, "selected", false);
      selected = key;
      setState(selected, "selected", true);
      const nextPopup = L.popup({ closeButton: false, maxWidth: 320, className: "admin-boundary-leaflet-popup" })
        .setLatLng(event.latlng)
        .setContent(popupContent(key.sourceLayer, withParentNames(feature.properties ?? {}, parents)));
      if (!parents && manifest.parent_names_url && feature.properties && "parent_tp_id" in feature.properties) {
        const properties = feature.properties;
        void parentsReady.then(() => {
          if (active && popup === nextPopup && parents) nextPopup.setContent(popupContent(key.sourceLayer, withParentNames(properties, parents)));
        });
      }
      nextPopup.on("remove", () => {
        setState(key, "selected", false);
        if (sameFeature(selected, key)) selected = null;
        if (popup === nextPopup) popup = null;
      });
      popup = nextPopup;
      nextPopup.openOn(leafletMap);
    };
    const clearHover = () => {
      setState(hovered, "hover", false);
      hovered = null;
      leafletMap.getContainer().style.cursor = "";
    };
    const onDoubleClick = (event: L.LeafletMouseEvent) => {
      if (!interactiveRef.current || !map.isStyleLoaded()) return;
      const feature = queryFeature(event);
      if (!feature?.sourceLayer) return;
      const levels = RENDER_ORDER.filter(id => manifest.layers.some(layer => layer.id === id));
      const next = manifest.layers.find(layer => layer.id === levels[levels.indexOf(feature.sourceLayer!) - 1]);
      const props = feature.properties ?? {};
      const box = ["bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy"].map(key => Number(props[key]));
      // Prefer the full extent stored in the tiles; the tile geometry is clipped and misleading for large areas.
      const bounds = box.every(Number.isFinite) ? L.latLngBounds([box[1], box[0]], [box[3], box[2]]) : null;
      let zoom = leafletMap.getZoom() + 1;
      let center = event.latlng;
      if (bounds) {
        center = bounds.getCenter();
        zoom = Math.max(zoom, leafletMap.getBoundsZoom(bounds, false));
      }
      if (next) zoom = Math.max(zoom, next.min_zoom);
      leafletMap.setView(center, Math.min(zoom, leafletMap.getMaxZoom()));
    };
    const doubleClickZoom = leafletMap.doubleClickZoom.enabled();
    leafletMap.doubleClickZoom.disable();
    const onLoad = () => {
      if (!active) return;
      leafletMap.on("mousemove", onMove);
      leafletMap.on("click", onClick);
      leafletMap.on("dblclick", onDoubleClick);
      leafletMap.on("mouseout", clearHover);
    };
    const onMapError = (event: ErrorEventType["error"]) => onErrorRef.current(event.error.message);
    map.on("error", onMapError);
    if (map.isStyleLoaded()) onLoad();
    else map.once("load", onLoad);

    return () => {
      active = false;
      cancelAnimationFrame(frame);
      map.off("load", onLoad);
      map.off("error", onMapError);
      leafletMap.off("mousemove", onMove);
      leafletMap.off("click", onClick);
      leafletMap.off("dblclick", onDoubleClick);
      if (doubleClickZoom) leafletMap.doubleClickZoom.enable();
      leafletMap.off("mouseout", clearHover);
      clearHover();
      popup?.remove();
      leafletLayer.remove();
      layerContainer.current = null;
    };
  }, [leafletMap, manifest.url, manifest.version]);

  return null;
}
