import { Fragment, lazy, Suspense, useEffect, useLayoutEffect, useRef } from "react";
import { MapContainer, TileLayer, GeoJSON, ImageOverlay, Pane, Polyline, Polygon, CircleMarker, Tooltip, useMap } from "react-leaflet";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { DrawState, DrawEvent, Pt, rectPolygon } from "../lib/drawing";
import { Box, pad } from "../lib/bounds";
import type { BoundaryTileManifest } from "./AdministrativeBoundaryTiles";

const AdministrativeBoundaryTiles = lazy(() => import("./AdministrativeBoundaryTiles"));

const toPt = (map: L.Map, e: MouseEvent | PointerEvent): Pt => { const cp = map.mouseEventToContainerPoint(e); const ll = map.containerPointToLatLng(cp); return { lat: ll.lat, lng: ll.lng, x: cp.x, y: cp.y }; };
const fromLeaflet = (e: L.LeafletMouseEvent): Pt => ({ lat: e.latlng.lat, lng: e.latlng.lng, x: e.containerPoint.x, y: e.containerPoint.y });
export interface SearchLocation { lat: number; lon: number; name: string; inside_region: boolean }

/** Hard navigation limits from the config: maxBounds + viscosity 1 + a minimum zoom that keeps the allowed area in view. */
function Limits({ nav, region, searchLocation }: { nav: Box; region: Box; searchLocation: SearchLocation | null }) {
  const map = useMap();
  useEffect(() => {
    const lb = L.latLngBounds([nav[1], nav[0]], [nav[3], nav[2]]);
    if (searchLocation && !searchLocation.inside_region) {
      const dx = Math.max((region[2] - region[0]) * 0.2, 0.1);
      const dy = Math.max((region[3] - region[1]) * 0.2, 0.1);
      lb.extend([Math.max(-85, searchLocation.lat - dy), Math.max(-180, searchLocation.lon - dx)]);
      lb.extend([Math.min(85, searchLocation.lat + dy), Math.min(180, searchLocation.lon + dx)]);
    }
    map.setMaxBounds(lb); (map.options as any).maxBoundsViscosity = 1.0;
    map.setMinZoom(Math.max(1, map.getBoundsZoom(lb, false)));
  }, [map, nav, region, searchLocation]);
  useEffect(() => { map.fitBounds([[region[1], region[0]], [region[3], region[2]]]); }, [map]); // eslint-disable-line
  return null;
}
function SearchMarker({ location }: { location: SearchLocation }) {
  const map = useMap();
  useEffect(() => {
    const frame = requestAnimationFrame(() => map.flyTo([location.lat, location.lon], 13, { duration: 0.8 }));
    return () => cancelAnimationFrame(frame);
  }, [location, map]);
  return <CircleMarker center={[location.lat, location.lon]} radius={9} interactive={false} pathOptions={{ color: "#fff", weight: 3, fillColor: "#1c6b49", fillOpacity: 1 }}>
    <Tooltip direction="top" offset={[0, -8]}>{location.name}</Tooltip>
  </CircleMarker>;
}

/** Pointer events -> state-machine events. The map's own drag and double-click zoom are disabled while a tool is armed. */
function DrawController({ state, dispatch }: { state: DrawState; dispatch: (e: DrawEvent) => void }) {
  const map = useMap(); const st = useRef(state); st.current = state; const armed = state.tool !== "none";
  useEffect(() => {
    const c = map.getContainer();
    if (armed) { map.dragging.disable(); map.doubleClickZoom.disable(); c.style.cursor = "crosshair"; c.style.touchAction = "none"; }
    else { map.dragging.enable(); map.doubleClickZoom.enable(); c.style.cursor = ""; c.style.touchAction = ""; }
    return () => { map.dragging.enable(); map.doubleClickZoom.enable(); c.style.cursor = ""; c.style.touchAction = ""; };
  }, [armed, map]);
  useEffect(() => {
    const c = map.getContainer();
    const down = (e: PointerEvent) => { if (st.current.tool !== "rectangle" || e.button !== 0 || (e.target as HTMLElement).closest(".leaflet-control,.float")) return; c.setPointerCapture(e.pointerId); e.preventDefault(); dispatch({ t: "pointerDown", p: toPt(map, e) }); };
    const move = (e: PointerEvent) => dispatch({ t: "pointerMove", p: toPt(map, e) });
    const up = (e: PointerEvent) => { if (st.current.phase !== "dragging") return; try { c.releasePointerCapture(e.pointerId); } catch { /* released */ } dispatch({ t: "pointerUp", p: toPt(map, e) }); };
    const cancel = () => dispatch({ t: "pointerCancel" });
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") dispatch({ t: "cancel" }); if (e.key === "Enter" && st.current.tool === "polygon") dispatch({ t: "finish" }); };
    c.addEventListener("pointerdown", down); c.addEventListener("pointermove", move); c.addEventListener("pointerup", up); c.addEventListener("pointercancel", cancel);
    window.addEventListener("blur", cancel); window.addEventListener("keydown", key);
    const click = (e: L.LeafletMouseEvent) => dispatch({ t: "click", p: fromLeaflet(e) }); const dbl = (e: L.LeafletMouseEvent) => dispatch({ t: "dblClick", p: fromLeaflet(e) });
    map.on("click", click); map.on("dblclick", dbl);
    return () => { c.removeEventListener("pointerdown", down); c.removeEventListener("pointermove", move); c.removeEventListener("pointerup", up); c.removeEventListener("pointercancel", cancel);
      window.removeEventListener("blur", cancel); window.removeEventListener("keydown", key); map.off("click", click); map.off("dblclick", dbl); };
  }, [map, dispatch]);
  return null;
}
function Expose({ onMap }: { onMap: (m: L.Map) => void }) { const m = useMap(); useEffect(() => onMap(m), [m]); return null; } // eslint-disable-line
function InvalidateOnResize() {
  const map = useMap();
  useEffect(() => {
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => map.invalidateSize({ pan: false }));
    });
    observer.observe(map.getContainer());
    return () => { observer.disconnect(); cancelAnimationFrame(frame); };
  }, [map]);
  return null;
}
function ComparePaneClip({ position, layers }: { position: number; layers: ComparisonLayer[] }) {
  const map = useMap();
  const signature = layers.map(layer => `${layer.id}:${layer.left ? 1 : 0}${layer.right ? 1 : 0}`).join("|");
  useLayoutEffect(() => {
    let zoomAnimating = false;
    let zoomFrame = 0;
    let updateFrame = 0;
    const updateImages = () => {
      const mapBounds = map.getContainer().getBoundingClientRect();
      const dividerX = mapBounds.left + mapBounds.width * position / 100;
      const clipImage = (paneName: string, side: "left" | "right", enabled: boolean) => {
        const image = map.getPane(paneName)?.querySelector("img");
        if (!image) return;
        if (!enabled) {
          image.style.clipPath = "none";
          return;
        }
        const percent = comparisonImageClipPercent(dividerX, image.getBoundingClientRect());
        image.style.clipPath = side === "left"
          ? `inset(0 ${100 - percent}% 0 0)`
          : `inset(0 0 0 ${percent}%)`;
      };
      for (const layer of layers) {
        clipImage(`compare-${layer.id}-left`, "left", !!layer.right);
        clipImage(`compare-${layer.id}-right`, "right", !!layer.left);
      }
    };
    const scheduleUpdate = () => {
      cancelAnimationFrame(updateFrame);
      updateFrame = requestAnimationFrame(updateImages);
    };
    const observeImages = new MutationObserver(scheduleUpdate);
    const observedPanes = new Set<HTMLElement>();
    const observePanes = () => {
      for (const name of layers.flatMap(layer => [`compare-${layer.id}-left`, `compare-${layer.id}-right`])) {
        const pane = map.getPane(name);
        if (!pane || observedPanes.has(pane)) continue;
        observedPanes.add(pane);
        observeImages.observe(pane, { childList: true, subtree: true });
        pane.addEventListener("load", scheduleUpdate, true);
      }
      scheduleUpdate();
    };
    const paneObserver = new MutationObserver(observePanes);
    paneObserver.observe(map.getContainer(), { childList: true, subtree: true });
    observePanes();
    const observer = new ResizeObserver(scheduleUpdate);
    observer.observe(map.getContainer());
    const onZoomAnimation = () => {
      zoomAnimating = true;
      cancelAnimationFrame(zoomFrame);
      const updateDuringZoom = () => {
        updateImages();
        if (zoomAnimating) zoomFrame = requestAnimationFrame(updateDuringZoom);
      };
      zoomFrame = requestAnimationFrame(updateDuringZoom);
    };
    const onZoomEnd = () => {
      zoomAnimating = false;
      cancelAnimationFrame(zoomFrame);
      updateImages();
    };
    map.on("move zoom viewreset", scheduleUpdate);
    map.on("zoomanim", onZoomAnimation);
    map.on("zoomend", onZoomEnd);
    updateImages();
    return () => {
      cancelAnimationFrame(updateFrame);
      cancelAnimationFrame(zoomFrame);
      observer.disconnect();
      observeImages.disconnect();
      paneObserver.disconnect();
      for (const pane of observedPanes) {
        pane.removeEventListener("load", scheduleUpdate, true);
        const image = pane.querySelector("img");
        if (image) image.style.clipPath = "";
      }
      map.off("move zoom viewreset", scheduleUpdate);
      map.off("zoomanim", onZoomAnimation);
      map.off("zoomend", onZoomEnd);
    };
  }, [map, position, signature]); // eslint-disable-line
  return null;
}

export function comparisonImageClipPercent(clientX: number, imageBounds: Pick<DOMRect, "left" | "width">): number {
  if (imageBounds.width <= 0) return 50;
  return Math.max(0, Math.min(100, (clientX - imageBounds.left) / imageBounds.width * 100));
}

export function comparisonPositionFromClientX(clientX: number, mapBounds: Pick<DOMRect, "left" | "width">): number {
  if (mapBounds.width <= 0) return 50;
  return Math.max(0, Math.min(100, (clientX - mapBounds.left) / mapBounds.width * 100));
}

function ComparisonDivider({ position, leftPeriod, rightPeriod, onPositionChange }: {
  position: number;
  leftPeriod: string;
  rightPeriod: string;
  onPositionChange: (position: number) => void;
}) {
  const map = useMap();
  const handle = useRef<HTMLButtonElement>(null);
  const updatePosition = (clientX: number) => {
    onPositionChange(comparisonPositionFromClientX(clientX, map.getContainer().getBoundingClientRect()));
  };
  useEffect(() => {
    const element = handle.current;
    if (!element) return;
    L.DomEvent.disableClickPropagation(element);
    return () => { L.DomEvent.off(element, "mousedown touchstart dblclick contextmenu", L.DomEvent.stopPropagation); };
  }, []);
  return <div className="map-comparison-divider" style={{ left: `${position}%` }}>
    <div className="map-comparison-line" />
    <button
      ref={handle}
      type="button"
      className="map-comparison-handle"
      role="slider"
      aria-label="Map comparison divider"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(position)}
      aria-valuetext={`Left ${leftPeriod}, right ${rightPeriod}`}
      onPointerDown={event => {
        event.stopPropagation();
        event.currentTarget.setPointerCapture(event.pointerId);
        updatePosition(event.clientX);
      }}
      onPointerMove={event => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        event.stopPropagation();
        updatePosition(event.clientX);
      }}
      onPointerUp={event => {
        event.stopPropagation();
        if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
      }}
      onKeyDown={event => {
        if (event.key === "ArrowLeft") onPositionChange(Math.max(0, position - 2));
        if (event.key === "ArrowRight") onPositionChange(Math.min(100, position + 2));
      }}
    >
      <span aria-hidden="true">↔</span>
    </button>
  </div>;
}

export interface Overlay { url: string; bounds: [[number, number], [number, number]]; opacity: number }
export interface Basemap { id: string; url: string; subdomains: string; max_zoom: number; attribution: string }
export interface CoverageLayer { type: "FeatureCollection"; features: any[]; aggregated?: boolean; resolution_km?: number }
const coverageColor = (years: number) => years >= 7 ? "#087f5b" : years >= 4 ? "#34a47b" : years >= 2 ? "#f2b84b" : "#f6e7a6";
const coverageShareColor = (percent: number) => percent >= 80 ? "#087f5b" : percent >= 50 ? "#34a47b" : percent >= 20 ? "#f2b84b" : percent >= 5 ? "#f6e7a6" : "#f3f1de";
export interface ComparisonLayer { id: string; zIndex: number; left: Overlay | null; right: Overlay | null }
export interface ComparisonOverlays { layers: ComparisonLayer[]; position: number }
interface Props { nav: Box; region: Box; basemap: Basemap; aoi: any | null; vegetationOverlay: Overlay | null; waterOverlay: Overlay | null; comparison?: ComparisonOverlays | null; onComparisonPositionChange?: (position: number) => void; compareLeftPeriod?: string; compareRightPeriod?: string; boundaryTiles?: BoundaryTileManifest | null; boundariesVisible?: boolean; boundariesInteractive?: boolean; onBoundaryTileError?: (message: string) => void; coverage?: CoverageLayer | null; draw: DrawState; dispatch: (e: DrawEvent) => void; onMap: (m: L.Map) => void; searchLocation?: SearchLocation | null; markerVisible?: boolean }

export default function MapView({ nav, region, basemap, aoi, vegetationOverlay, waterOverlay, comparison = null, onComparisonPositionChange, compareLeftPeriod = "", compareRightPeriod = "", boundaryTiles = null, boundariesVisible = true, boundariesInteractive = true, onBoundaryTileError, coverage = null, draw, dispatch, onMap, searchLocation = null, markerVisible = true }: Props) {
  const ring = draw.vertices.map(v => [v.lat, v.lng] as [number, number]);
  const live = draw.hover && draw.phase === "drawing" ? [...ring, [draw.hover.lat, draw.hover.lng] as [number, number]] : ring;
  const rect = draw.phase === "dragging" && draw.start && draw.current ? rectPolygon(draw.start, draw.current).coordinates[0].map(([x, y]) => [y, x] as [number, number]) : null;
  const sub = basemap.subdomains ? basemap.subdomains.split("") : [];
  return (
    <MapContainer center={[(region[1] + region[3]) / 2, (region[0] + region[2]) / 2]} zoom={9} maxZoom={basemap.max_zoom} zoomSnap={0.5} style={{ height: "100%" }}>
      <TileLayer key={basemap.id} attribution={basemap.attribution} url={basemap.url} subdomains={sub.length ? sub : "abc"} maxZoom={basemap.max_zoom} />
      <Limits nav={nav} region={region} searchLocation={searchLocation} /><DrawController state={draw} dispatch={dispatch} /><Expose onMap={onMap} /><InvalidateOnResize />
      
      
      {vegetationOverlay && <Pane name="vegetationRaster" style={{ zIndex: 400 }}><ImageOverlay key={vegetationOverlay.url} url={vegetationOverlay.url} bounds={vegetationOverlay.bounds} opacity={vegetationOverlay.opacity} /></Pane>}
      {waterOverlay && <Pane name="waterRaster" style={{ zIndex: 405 }}><ImageOverlay key={waterOverlay.url} url={waterOverlay.url} bounds={waterOverlay.bounds} opacity={waterOverlay.opacity} /></Pane>}
      {coverage && <GeoJSON key={`coverage-${coverage.features.map(feature => `${feature.properties?.cell_id}-${feature.properties?.year_count}-${feature.properties?.coverage_pct}`).join("|")}`} data={coverage as any} style={feature => ({
        color: coverage.aggregated ? "#68766d" : coverageColor(Number(feature?.properties?.year_count ?? 0)),
        weight: coverage.aggregated ? 0.8 : 0.7,
        opacity: coverage.aggregated ? 0.75 : 0.9,
        fillColor: coverage.aggregated ? coverageShareColor(Number(feature?.properties?.coverage_pct ?? 0)) : coverageColor(Number(feature?.properties?.year_count ?? 0)),
        fillOpacity: coverage.aggregated ? 0.68 : 0.34,
      })} onEachFeature={(feature, layer) => {
        
        const count = Number(feature.properties?.year_count ?? 0);
        const yearList: number[] = Array.isArray(feature.properties?.years) ? feature.properties.years : [];
        const years = yearList.join(", ");
        if (feature.properties?.aggregated) {
          const covered = Number(feature.properties.covered_cells ?? 0);
          const total = Number(feature.properties.total_cells ?? 0);
          layer.bindTooltip(`${feature.properties.coverage_pct}% of cells cached (${covered}/${total})`, { sticky: true });
        } else {
          layer.bindTooltip(`${count} year${count === 1 ? "" : "s"} available`, { sticky: true });
        }
      }} />}
      {comparison && <>
        {comparison.layers.map(layer => <Fragment key={layer.id}>
          {layer.left && <Pane name={`compare-${layer.id}-left`} style={{ zIndex: layer.zIndex }}><ImageOverlay key={layer.left.url} url={layer.left.url} bounds={layer.left.bounds} opacity={layer.left.opacity} /></Pane>}
          {layer.right && <Pane name={`compare-${layer.id}-right`} style={{ zIndex: layer.zIndex }}><ImageOverlay key={layer.right.url} url={layer.right.url} bounds={layer.right.bounds} opacity={layer.right.opacity} /></Pane>}
        </Fragment>)}
        {comparison.layers.length > 0 && <ComparePaneClip position={comparison.position} layers={comparison.layers} />}
        {comparison.layers.some(layer => layer.left && layer.right) && onComparisonPositionChange && <ComparisonDivider position={comparison.position} leftPeriod={compareLeftPeriod} rightPeriod={compareRightPeriod} onPositionChange={onComparisonPositionChange} />}
      </>}
      {boundaryTiles && <Pane name="adminBoundaries" style={{ zIndex: 410, pointerEvents: "none" }}>
        <Suspense fallback={null}>
          <AdministrativeBoundaryTiles manifest={boundaryTiles} visible={boundariesVisible} interactive={boundariesInteractive} onError={message => onBoundaryTileError?.(message)} />
        </Suspense>
      </Pane>}
      <Pane name="adminDrawing" style={{ zIndex: 420 }}>
        {aoi && <GeoJSON key={JSON.stringify(aoi).length + ":" + JSON.stringify(aoi).slice(-24)} data={aoi} style={{ color: "#0f3d2a", weight: 2.2, fill: false }} />}
        {rect && <Polygon positions={rect} pathOptions={{ color: "#c26a00", weight: 2, fillOpacity: 0.1 }} />}
        {draw.tool === "polygon" && live.length > 1 && (live.length > 2 ? <Polygon positions={live} pathOptions={{ color: "#c26a00", weight: 2, fillOpacity: 0.1, dashArray: "4 4" }} /> : <Polyline positions={live} pathOptions={{ color: "#c26a00", weight: 2 }} />)}
        {draw.vertices.map((v, i) => <CircleMarker key={i} center={[v.lat, v.lng]} radius={4} pathOptions={{ color: "#c26a00", fillOpacity: 1 }} />)}
      </Pane>
      {searchLocation && markerVisible && <SearchMarker location={searchLocation} />}
    </MapContainer>
  );
}
