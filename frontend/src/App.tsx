import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import L from "leaflet";
import { get, post, upload, preview, searchPlaces, ApiError } from "./api";
import Logo from "./components/Logo";
import MapView, { CoverageLayer, Overlay, SearchLocation } from "./components/MapView";
import { BOUNDARY_LEVELS, BOUNDARY_STYLES, CSS_LINE_TYPES } from "./boundaryStyles";
import type { BoundaryTileManifest } from "./components/AdministrativeBoundaryTiles";
import ResultsPanel from "./components/ResultsPanel";
import WorkspaceStatusBar from "./components/WorkspaceStatusBar";
import type { MapViewSummary } from "./components/WorkspaceStatusBar";
import { reduce, initial, Tool } from "./lib/drawing";
import { Box, boxPolygon } from "./lib/bounds";
import { comparisonLeftCandidates, findAvailablePeriod, previousYearPeriod } from "./lib/comparison";
import { storeChip } from "./lib/format";

const KINDS: [string, string][] = [["class", "Monthly"], ["season", "Season"], ["annual", "Annual"]];
const DONE = ["completed", "failed", "interrupted"];
function mapLayer(product: string, kind: string, period: string) {
  if (product !== "water") return `${kind}:${period}`;
  if (kind === "annual") return `annual:${period}`;
  if (kind === "season") return `season:${period}`;
  return `class:${period}`;
}
function defaultComparisonPeriods(kind: string, periods: string[]): [string, string] {
  const latest = periods[periods.length - 1] ?? "";
  return [comparisonLeftCandidates(kind, periods, latest)[0] ?? latest, latest];
}

export default function App() {
  const [cfg, setCfg] = useState<any>(null); const [fatal, setFatal] = useState(""); const [store, setStore] = useState<any>(null);
  const [draw, dispatch] = useReducer(reduce, initial);
  const [geom, setGeom] = useState<any>(null); const [info, setInfo] = useState<any>(null); const [aoiErr, setAoiErr] = useState("");
  const [y0, setY0] = useState<number | "">(""); const [y1, setY1] = useState<number | "">("");
  const [vegetationAnalysis, setVegetationAnalysis] = useState<any>(null);
  const [waterAnalysis, setWaterAnalysis] = useState<any>(null);
  const [analysisProduct, setAnalysisProduct] = useState<"vegetation" | "water">("vegetation");
  const a = analysisProduct === "water" ? waterAnalysis : vegetationAnalysis;
  const [submitting, setSubmitting] = useState(false);
  const [runErr, setRunErr] = useState("");
  const [basemapId, setBasemapId] = useState(""); const [layers, setLayers] = useState<any>(null);
  const [showBasemaps, setShowBasemaps] = useState(false);
  const [kind, setKind] = useState("class"); const [sel, setSel] = useState(""); const [opacity, setOpacity] = useState(0.85);
  const [mapDisplayMode, setMapDisplayMode] = useState<"timeline" | "compare">("timeline");
  const [compareLeftPeriod, setCompareLeftPeriod] = useState(""); const [compareRightPeriod, setCompareRightPeriod] = useState("");
  const [comparePosition, setComparePosition] = useState(50);
  const [compareOverlays, setCompareOverlays] = useState<Record<string, { left: Overlay | null; right: Overlay | null }> | null>(null);
  const [compareLegends, setCompareLegends] = useState<Record<string, { left: any | null; right: any | null }> | null>(null);
  const [compareError, setCompareError] = useState("");
  const [showOpacity, setShowOpacity] = useState(false);
  const [vegetationVisible, setVegetationVisible] = useState(true);
  const [waterVisible, setWaterVisible] = useState(true);
  const [boundariesVisible, setBoundariesVisible] = useState(false);
  const [coverageVisible, setCoverageVisible] = useState(false);
  const [coverage, setCoverage] = useState<CoverageLayer | null>(null);
  const [coverageMessage, setCoverageMessage] = useState("");
  const [boundaryBusy, setBoundaryBusy] = useState(false);
  const [boundaryError, setBoundaryError] = useState("");
  const [boundaryTileManifest, setBoundaryTileManifest] = useState<BoundaryTileManifest | null>(null);
  const [boundaryMode, setBoundaryMode] = useState<"disabled" | "loading" | "tiles" | "error">("disabled");
  const [playing, setPlaying] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchLocation[]>([]);
  const [searchPanelOpen, setSearchPanelOpen] = useState(false);
  const [searchLocation, setSearchLocation] = useState<SearchLocation | null>(null);
  const [searchStatus, setSearchStatus] = useState("");
  const [searchError, setSearchError] = useState("");
  const [searchBusy, setSearchBusy] = useState(false);
  const [markerVisible, setMarkerVisible] = useState(false);
  const [vegetationOverlay, setVegetationOverlay] = useState<Overlay | null>(null);
  const [waterOverlay, setWaterOverlay] = useState<Overlay | null>(null);
  const [vegetationLegend, setVegetationLegend] = useState<any>(null);
  const [waterLegend, setWaterLegend] = useState<any>(null);
  const [ovErr, setOvErr] = useState("");
  const [climateSelection, setClimateSelection] = useState<{ geometry: any; startYear: number | ""; endYear: number | "" } | null>(null);
  const [previewSettledKey, setPreviewSettledKey] = useState("");
  const [helpOpen, setHelpOpen] = useState(false);
  const [mapView, setMapView] = useState<MapViewSummary | null>(null);
  const [mapInstance, setMapInstance] = useState<L.Map | null>(null);
  const map = useRef<L.Map | null>(null); const exportStarted = useRef<string | null>(null); const main = useRef<HTMLElement | null>(null); const searchRequest = useRef(0); const markerTimer = useRef<number | null>(null);
  const [panelWidth, setPanelWidth] = useState(45); const resizing = useRef(false);
  const autoZoomedAnalysis = useRef<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const searchPanel = useRef<HTMLDivElement>(null);
  const helpPanel = useRef<HTMLDivElement>(null);
  const basemapToggle = useRef<HTMLButtonElement>(null);
  const basemapPopover = useRef<HTMLDivElement>(null);
  const opacityToggle = useRef<HTMLButtonElement>(null);
  const opacityPopover = useRef<HTMLDivElement>(null);

  useEffect(() => { get("/api/config").then(c => { setCfg(c); setStore(c.store); setBasemapId(c.default_basemap); setY0(Math.max(c.start_year, c.water_start_year ?? c.start_year)); setY1(new Date().getFullYear()); }).catch(e => setFatal(e.message)); }, []);
  useEffect(() => { const h = setInterval(() => get("/api/store/status").then(setStore).catch(() => {}), 8000); return () => clearInterval(h); }, []);
  useEffect(() => {
    if (!helpOpen) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!helpPanel.current?.contains(event.target as Node)) setHelpOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setHelpOpen(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [helpOpen]);
  useEffect(() => {
    if (!showBasemaps) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!basemapToggle.current?.contains(target) && !basemapPopover.current?.contains(target)) setShowBasemaps(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setShowBasemaps(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [showBasemaps]);
  useEffect(() => {
    if (!showOpacity) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!opacityToggle.current?.contains(target) && !opacityPopover.current?.contains(target)) setShowOpacity(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setShowOpacity(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [showOpacity]);
  useEffect(() => {
    if (!searchPanelOpen) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!searchPanel.current?.contains(event.target as Node)) setSearchPanelOpen(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    return () => document.removeEventListener("pointerdown", closeOnOutsideClick);
  }, [searchPanelOpen]);
  useEffect(() => {
    if (!mapInstance) return;
    const updateView = () => {
      const bounds = mapInstance.getBounds();
      const southWest = bounds.getSouthWest();
      const northEast = bounds.getNorthEast();
      setMapView({
        widthKm: southWest.distanceTo(L.latLng(southWest.lat, northEast.lng)) / 1000,
        heightKm: southWest.distanceTo(L.latLng(northEast.lat, southWest.lng)) / 1000,
        lat: mapInstance.getCenter().lat,
        lon: mapInstance.getCenter().lng,
      });
    };
    updateView();
    mapInstance.on("moveend", updateView);
    mapInstance.on("resize", updateView);
    return () => {
      mapInstance.off("moveend", updateView);
      mapInstance.off("resize", updateView);
    };
  }, [mapInstance]);
  useEffect(() => {
    if (!mapInstance) return;
    if (!boundariesVisible) {
      setBoundaryMode(boundaryTileManifest ? "tiles" : "disabled");
      setBoundaryBusy(false);
      return;
    }
    if (boundaryTileManifest) {
      setBoundaryMode("tiles");
      setBoundaryBusy(false);
      setBoundaryError("");
      return;
    }
    let disposed = false;
    setBoundaryMode("loading");
    setBoundaryBusy(true);
    setBoundaryError("");
    get<BoundaryTileManifest>("/api/boundaries/tiles/manifest")
      .then(manifest => {
        if (disposed) return;
        setBoundaryTileManifest(manifest);
        setBoundaryMode("tiles");
      })
      .catch(error => {
        if (disposed) return;
        setBoundaryMode("error");
        setBoundaryError(error instanceof Error ? error.message : "Could not load administrative boundaries.");
      })
      .finally(() => {
        if (!disposed) setBoundaryBusy(false);
      });
    return () => { disposed = true; };
  }, [mapInstance, boundariesVisible, boundaryTileManifest]);
  useEffect(() => {
    if (!mapInstance || !coverageVisible) {
      setCoverage(null);
      setCoverageMessage("");
      return;
    }
    setCoverageMessage("Loading coverage…");
    let disposed = false;
    let timer = 0;
    let requestId = 0;
    const loadCoverage = async (id: number) => {
      const bounds = mapInstance.getBounds();
      const params = new URLSearchParams({
        west: bounds.getWest().toFixed(6), south: bounds.getSouth().toFixed(6),
        east: bounds.getEast().toFixed(6), north: bounds.getNorth().toFixed(6),
      });
      if (!disposed && id === requestId) setCoverageMessage("Loading coverage…");
      try {
        const response = await get<CoverageLayer & { message?: string | null }>(`/api/coverage?${params}`);
        if (!disposed && id === requestId) {
          setCoverage(response);
          setCoverageMessage(response.message ?? "");
        }
      } catch (error) {
        if (!disposed && id === requestId) {
          setCoverage(null);
          setCoverageMessage(error instanceof Error ? error.message : "Could not load data coverage.");
        }
      }
    };
    const scheduleLoad = () => {
      const id = ++requestId;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { void loadCoverage(id); }, 250);
    };
    mapInstance.on("moveend", scheduleLoad);
    scheduleLoad();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      mapInstance.off("moveend", scheduleLoad);
    };
  }, [mapInstance, coverageVisible, store?.last_processed_at]);
  const years: number[] = store?.years_available ?? [];
  const firstSelectableYear = cfg ? Math.max(cfg.start_year, cfg.water_start_year ?? cfg.start_year) : 0;
  const selectableYears = cfg ? Array.from({ length: new Date().getFullYear() - firstSelectableYear + 1 }, (_, i) => firstSelectableYear + i) : [];

  // ---- area of interest
  const accept = useCallback(async (g: any, pre?: any) => {
    setAoiErr(""); setInfo(null);
    try { const v = pre ?? await post("/api/aoi/validate", { geometry: g }); setGeom(v.geometry); setInfo(v); } catch (e) { setGeom(null); setAoiErr((e as ApiError).message); }
  }, []);
  useEffect(() => { if (draw.result) { const g = draw.result; dispatch({ t: "consume" }); accept(g); } }, [draw.result, accept]);
  const tool = (t: Tool) => dispatch({ t: "selectTool", tool: draw.tool === t ? "none" : t });
  const clear = () => {
    void post<{ cancelled: number; requested: number }>("/api/jobs/cancel-all", {}).catch(error => {
      setRunErr(`Could not cancel background jobs: ${error instanceof Error ? error.message : "request failed"}`);
    });
    setGeom(null); setInfo(null); setAoiErr(""); setVegetationAnalysis(null); setWaterAnalysis(null); setVegetationOverlay(null); setWaterOverlay(null); setVegetationLegend(null); setWaterLegend(null); setLayers(null); setClimateSelection(null); setPlaying(false); setMapDisplayMode("timeline"); setCompareOverlays(null); setCompareLegends(null); setCompareError(""); dispatch({ t: "selectTool", tool: "none" });
  };
  const zoomAoi = () => {
    if (!info || !map.current) return;
    map.current.invalidateSize({ pan: false });
    map.current.fitBounds([[info.bbox[1], info.bbox[0]], [info.bbox[3], info.bbox[2]]], { padding: [40, 40] });
  };
  const onFile = async (f?: File) => { if (!f) return; try { accept(null, await upload("/api/aoi/upload", f)); } catch (e) { setAoiErr((e as ApiError).message); } };
  const useView = () => { const b = map.current!.getBounds(); accept(boxPolygon([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()])); };

  // ---- analysis lifecycle
  const run = async () => {
    setSubmitting(true);
    setRunErr(""); setVegetationAnalysis(null); setWaterAnalysis(null); setAnalysisProduct("vegetation"); setVegetationOverlay(null); setWaterOverlay(null); setVegetationLegend(null); setWaterLegend(null); setLayers(null); setPlaying(false); setMapDisplayMode("timeline"); setCompareOverlays(null); setCompareLegends(null); setCompareError(""); setVegetationVisible(true); setWaterVisible(true); exportStarted.current = null;
    setClimateSelection({ geometry: geom, startYear: y0, endYear: y1 });
    const body = { geometry: geom, start_year: y0, end_year: y1 };
    const submitted = await Promise.allSettled([
      post("/api/analyses", { ...body, product: "vegetation" }),
      post("/api/analyses", { ...body, product: "water" }),
    ]);
    const results = await Promise.all(submitted.map(async (response) => {
      if (response.status === "rejected") return response;
      try { return { status: "fulfilled" as const, value: await get(`/api/analyses/${response.value.id}`) }; }
      catch (reason) { return { status: "rejected" as const, reason }; }
    }));
    if (results[0].status === "fulfilled") setVegetationAnalysis(results[0].value);
    if (results[1].status === "fulfilled") setWaterAnalysis(results[1].value);
    const failed = results.find((result): result is PromiseRejectedResult => result.status === "rejected");
    if (failed) setRunErr(`Could not start both analyses: ${failed.reason instanceof Error ? failed.reason.message : "request failed"}`);
    setSubmitting(false);
  };
  useEffect(() => {
    const pending = [
      { analysis: vegetationAnalysis, update: setVegetationAnalysis },
      { analysis: waterAnalysis, update: setWaterAnalysis },
    ].filter(({ analysis }) => analysis && (!DONE.includes(analysis.status) || ["queued", "running"].includes(analysis.export?.status)));
    if (!pending.length) return;
    const h = setInterval(() => {
      pending.forEach(({ analysis, update }) => {
        void get(`/api/analyses/${analysis.id}`).then(update).catch(() => {});
      });
    }, 1000);
    return () => clearInterval(h);
  }, [vegetationAnalysis?.id, vegetationAnalysis?.status, vegetationAnalysis?.export?.status,
    waterAnalysis?.id, waterAnalysis?.status, waterAnalysis?.export?.status]);
  useEffect(() => {
    if (a?.status !== "completed") return; get(`/api/analyses/${a.id}/layers`).then(l => {
      setLayers(l); setKind("class"); setSel(l.months[l.months.length - 1] ?? "");
      const [left, right] = defaultComparisonPeriods("class", l.months);
      setCompareLeftPeriod(left); setCompareRightPeriod(right); setMapDisplayMode("timeline");
    }).catch(() => {});
  }, [a?.id, a?.status]);
  const options: string[] = useMemo(
    () => !layers ? [] : kind === "annual" ? layers.years.map(String) : kind === "season" ? layers.seasons : layers.months,
    [layers, kind],
  );
  useEffect(() => { if (layers && !options.includes(sel)) setSel(options[options.length - 1] ?? ""); }, [kind, layers]); // eslint-disable-line
  useEffect(() => {
    if (!layers) return;
    const [left, right] = defaultComparisonPeriods(kind, options);
    setCompareLeftPeriod(left); setCompareRightPeriod(right);
  }, [kind, layers]); // eslint-disable-line
  useEffect(() => {
    if (mapDisplayMode !== "compare" || !a || a.status !== "completed" || !options.length) return;
    let cancelled = false;
    const resolveDefaults = async () => {
      const isAvailable = async (period: string) => {
        try {
          const image = await preview(a.id, mapLayer(a.product, kind, period));
          URL.revokeObjectURL(image.url);
          return true;
        } catch (error) {
          if (error instanceof ApiError && error.code === "layer_not_found") return false;
          throw error;
        }
      };
      const right = await findAvailablePeriod([...options].reverse(), isAvailable);
      if (!right || cancelled) return;
      const left = await findAvailablePeriod(comparisonLeftCandidates(kind, options, right), isAvailable);
      if (cancelled) return;
      setCompareRightPeriod(right);
      setCompareLeftPeriod(left || right);
    };
    void resolveDefaults().catch(error => {
      if (!cancelled) setCompareError(error instanceof Error ? error.message : "Could not check comparison periods.");
    });
    return () => { cancelled = true; };
  }, [mapDisplayMode, a?.id, a?.status, kind, layers]); // eslint-disable-line
  useEffect(() => {
    if (!playing) return;
    const frame = window.setTimeout(() => {
      const index = options.indexOf(sel);
      if (index < 0 || index >= options.length - 1) setPlaying(false);
      else setSel(options[index + 1]);
    }, 1000);
    return () => window.clearTimeout(frame);
  }, [playing, options, sel]);
  useEffect(() => {
    if (mapDisplayMode !== "timeline" || !sel || !options.includes(sel) ||
        ![vegetationAnalysis, waterAnalysis].some(analysis => analysis?.status === "completed")) return;
    let dead = false;
    const key = `${a?.id}:${kind}:${sel}`;
    setPreviewSettledKey("");
    setOvErr("");
    const products = [
      { product: "vegetation", analysis: vegetationAnalysis },
      { product: "water", analysis: waterAnalysis },
    ] as const;
    const requests = products.map(async ({ product, analysis }) => {
      if (analysis?.status !== "completed") return { product, image: null, error: null };
      try {
        const image = await preview(analysis.id, mapLayer(product, kind, sel));
        return { product, image, error: null };
      } catch (error) {
        if (error instanceof ApiError && error.code === "layer_not_found") {
          return { product, image: null, error: null };
        }
        return { product, image: null, error };
      }
    });
    void Promise.all(requests).then(results => {
      if (dead) {
        results.forEach(result => { if (result.image) URL.revokeObjectURL(result.image.url); });
        return;
      }
      const vegetation = results.find(result => result.product === "vegetation");
      const water = results.find(result => result.product === "water");
      setVegetationOverlay(vegetation?.image ? { ...vegetation.image, opacity } : null);
      setWaterOverlay(water?.image ? { ...water.image, opacity } : null);
      setVegetationLegend(vegetation?.image?.legend ?? null);
      setWaterLegend(water?.image?.legend ?? null);
      const errors = results.filter(result => result.error).map(result =>
        `${result.product === "water" ? "Surface Water" : "Vegetation"}: ${result.error instanceof Error ? result.error.message : "Could not load the map layer."}`,
      );
      setOvErr(errors.join(" "));
      setPreviewSettledKey(key);
    });
    return () => { dead = true; };
  }, [vegetationAnalysis?.id, vegetationAnalysis?.status, waterAnalysis?.id, waterAnalysis?.status,
    a?.id, kind, sel, layers, mapDisplayMode, options]);
  useEffect(() => {
    const completed = ([["vegetation", vegetationAnalysis], ["water", waterAnalysis]] as const)
      .filter(([, analysis]) => analysis?.status === "completed");
    if (mapDisplayMode !== "compare" || !completed.length || !options.includes(compareLeftPeriod) || !options.includes(compareRightPeriod)) {
      setCompareOverlays(null); setCompareLegends(null); setCompareError("");
      return;
    }
    let cancelled = false;
    const urls: string[] = [];
    setCompareOverlays(null); setCompareLegends(null); setCompareError("");
    Promise.all(completed.map(async ([product, analysis]) => {
      const [left, right] = await Promise.allSettled([
        preview(analysis!.id, mapLayer(product, kind, compareLeftPeriod)),
        preview(analysis!.id, mapLayer(product, kind, compareRightPeriod)),
      ]);
      return { product, left, right };
    })).then(results => {
      const value = (result: PromiseSettledResult<any>) => result.status === "fulfilled" ? result.value : null;
      const loaded = results.map(({ product, left, right }) => ({ product, left: value(left), right: value(right), failure: [left, right].find((r): r is PromiseRejectedResult => r.status === "rejected") }));
      if (cancelled) { loaded.forEach(item => { if (item.left) URL.revokeObjectURL(item.left.url); if (item.right) URL.revokeObjectURL(item.right.url); }); return; }
      loaded.forEach(item => { if (item.left) urls.push(item.left.url); if (item.right) urls.push(item.right.url); });
      if (!loaded.some(item => item.left || item.right)) {
        setCompareError(loaded.find(item => item.failure)?.failure?.reason?.message ?? "Neither selected period has a map available for this AOI.");
        return;
      }
      const overlays: Record<string, { left: Overlay | null; right: Overlay | null }> = {};
      const legends: Record<string, { left: any | null; right: any | null }> = {};
      loaded.forEach(item => {
        overlays[item.product] = { left: item.left ? { ...item.left, opacity } : null, right: item.right ? { ...item.right, opacity } : null };
        legends[item.product] = { left: item.left?.legend ?? null, right: item.right?.legend ?? null };
      });
      setCompareOverlays(overlays); setCompareLegends(legends);
      const missing = loaded.filter(item => !item.left || !item.right).map(item => `${item.product === "water" ? "Surface Water" : "Vegetation"} (${item.left ? "right" : "left"} period)`);
      if (missing.length) setCompareError(`No valid map for ${missing.join(", ")} in this AOI. Choose another period to compare.`);
    });
    return () => { cancelled = true; urls.forEach(url => URL.revokeObjectURL(url)); };
  }, [mapDisplayMode, vegetationAnalysis?.id, vegetationAnalysis?.status, waterAnalysis?.id, waterAnalysis?.status, kind, compareLeftPeriod, compareRightPeriod, options]);
  useEffect(() => {
    if (!a || a.status !== "completed" || !a.result || !layers || !sel || !options.includes(sel) ||
        previewSettledKey !== `${a.id}:${kind}:${sel}` || autoZoomedAnalysis.current === a.id) return;
    const frame = window.requestAnimationFrame(() => {
      if (!info || !map.current) return;
      autoZoomedAnalysis.current = a.id;
      map.current.invalidateSize({ pan: false });
      map.current.fitBounds([[info.bbox[1], info.bbox[0]], [info.bbox[3], info.bbox[2]]], { padding: [40, 40] });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [a?.id, a?.status, a?.result, layers, sel, options, previewSettledKey, kind, info]);
  const step = (d: number) => { const i = options.indexOf(sel) + d; if (i >= 0 && i < options.length) setSel(options[i]); };
  const togglePlayback = () => {
    if (playing) { setPlaying(false); return; }
    if (options.length < 2) return;
    if (options.indexOf(sel) >= options.length - 1) setSel(options[0]);
    setPlaying(true);
  };
  const selectSearchResult = (location: SearchLocation) => {
    setSearchLocation(location);
    setMarkerVisible(true);
    setSearchPanelOpen(false);
    setSearchStatus(location.inside_region
      ? "Location is inside the available data boundary."
      : "Outside available data boundary. Analysis is only available inside the red boundary.");
    if (markerTimer.current != null) window.clearTimeout(markerTimer.current);
    markerTimer.current = window.setTimeout(() => setMarkerVisible(false), 10000);
  };
  const submitLocationSearch = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const query = searchQuery.trim();
    if (query.length < 2) { setSearchError("Enter at least 2 characters to search."); return; }
    const requestId = ++searchRequest.current;
    setSearchBusy(true); setSearchError(""); setSearchStatus(""); setSearchResults([]);
    setSearchPanelOpen(true);
    try {
      const response = await searchPlaces<{ results: SearchLocation[] }>(query);
      if (requestId !== searchRequest.current) return;
      setSearchResults(response.results);
      if (!response.results.length) setSearchError("No matching locations found. Try a more specific search.");
    } catch (error) {
      if (requestId === searchRequest.current) setSearchError((error as ApiError).message);
    } finally {
      if (requestId === searchRequest.current) setSearchBusy(false);
    }
  };

  const startExport = async () => {
    if (!a) return; if (a.export?.status === "ready") { window.location.href = `/api/analyses/${a.id}/download/zip`; return; }
    try {
      await post(`/api/analyses/${a.id}/export`);
      exportStarted.current = a.id;
      const updated = await get(`/api/analyses/${a.id}`);
      if (analysisProduct === "water") setWaterAnalysis(updated); else setVegetationAnalysis(updated);
    } catch (e) { setRunErr((e as ApiError).message); }
  };
  useEffect(() => { if (a?.export?.status === "ready" && exportStarted.current === a.id) { exportStarted.current = null; window.location.href = `/api/analyses/${a.id}/download/zip`; } }, [a?.export?.status, a?.id]);
  const resizePanel = (clientX: number) => {
    const bounds = main.current?.getBoundingClientRect();
    if (bounds && bounds.width > 0) setPanelWidth(Math.max(22, Math.min(65, (bounds.right - clientX) / bounds.width * 100)));
  };
  const finishResize = () => { resizing.current = false; document.body.style.cursor = ""; document.body.style.userSelect = ""; };

  const basemap = useMemo(() => cfg?.basemaps.find((b: any) => b.id === basemapId) ?? cfg?.basemaps[0], [cfg, basemapId]);
  if (fatal) return <div style={{ padding: 32 }}><h2>Backend not reachable</h2><p className="err">{fatal}</p><p>Start it with <code>scripts\start-backend.ps1</code>, then reload.</p></div>;
  if (!cfg || !basemap) return <div style={{ padding: 32 }} className="muted">Loading…</div>;

  const busy = submitting || [vegetationAnalysis, waterAnalysis].some(analysis => analysis && !DONE.includes(analysis.status));
  const canRun = !!geom && y0 !== "" && y1 !== "" && y0 <= y1 && !busy && store?.ready;
  const showAnalysisPanel = [vegetationAnalysis, waterAnalysis].some(analysis => analysis?.status === "completed" && !!analysis.result);
  const pendingAnalyses = [vegetationAnalysis, waterAnalysis].filter(analysis => analysis && !DONE.includes(analysis.status));
  const runningAnalysis = pendingAnalyses.find(analysis => analysis.status !== "queued") ?? pendingAnalyses[0];
  const waitingProducts = pendingAnalyses.filter(analysis => analysis !== runningAnalysis).map(analysis => analysis.product === "water" ? "Surface Water" : "Vegetation");
  const statusAnalysis = runningAnalysis ?? a;
  const completedProducts = [
    vegetationAnalysis?.status === "completed" && vegetationAnalysis.result ? "Vegetation" : null,
    waterAnalysis?.status === "completed" && waterAnalysis.result ? "Surface Water" : null,
  ].filter(Boolean);
  const pr = statusAnalysis?.progress; const pct = pr?.total ? Math.round(100 * pr.done / pr.total) : 0;
  const downloadStatus = store ? storeChip(store) : null;

  const renderLegendContent = (value: any) => value && <div className="layer-legend">
    {value.type === "classes" ? value.items.map((item: any) => <div key={item.label}><span className={item.color ? "sw" : "sw no-data"} style={{ background: item.color ?? "repeating-linear-gradient(45deg,#d5dad7,#d5dad7 2px,#fff 2px,#fff 4px)" }} />{item.label}</div>)
      : <><div className="grad" style={{ background: `linear-gradient(90deg, ${value.stops.map((stop: any) => stop[1]).join(",")})` }} /><div className="lbls"><span>{value.min}</span><span>{value.max}</span></div><div className="muted">{value.unit}</div></>}
    {value.note && <div className="muted layer-legend-note">{value.note}</div>}
  </div>;
  return (<div className="shell">
    <header className="top">
      <div className="brand">
        <Logo size={35} />
        <span className="brand-copy">
          <span className="brand-name"><span className="brand-terra">Terra</span><span className="brand-pulse">Pulse</span></span>
          <span className="brand-tagline">A satellite lens on environmental change</span>
        </span>
      </div>
      <div className="map-search" ref={searchPanel}>
        <form className="map-search-form" onSubmit={submitLocationSearch} role="search">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.3" /><path d="m15.5 15.5 5 5" /></svg>
          <input value={searchQuery} onChange={e => { setSearchQuery(e.target.value); setSearchPanelOpen(false); setSearchResults([]); setSearchStatus(""); setSearchError(""); }} placeholder="Search places or addresses" aria-label="Search places or addresses" />
          <button type="submit" aria-label="Search locations" disabled={searchBusy}>
            {searchBusy ? <span className="search-spinner" aria-hidden="true" /> : "Search"}
          </button>
        </form>
        {searchPanelOpen && (searchError || searchStatus || searchResults.length > 0) && <div className="search-popover">
          {searchError && <div className="search-message err" role="alert">{searchError}</div>}
          {searchStatus && <div className={`search-message${searchLocation?.inside_region ? " inside" : " outside"}`} role="status">{searchStatus}</div>}
          {!!searchResults.length && <div className="search-results" role="listbox" aria-label="Location search results">
            {searchResults.map((result, index) => <button key={`${result.lat}:${result.lon}:${index}`} type="button" role="option" aria-selected={searchLocation?.lat === result.lat && searchLocation?.lon === result.lon} onClick={() => selectSearchResult(result)}>
              <span>{result.name}</span><small>{result.inside_region ? "Inside available region" : "Outside available region"}</small>
            </button>)}
            <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">Search by OpenStreetMap</a>
          </div>}
        </div>}
      </div>
      <div className="header-actions">
        <div className="help-control" ref={helpPanel}>
          <button className="help-toggle" type="button" aria-label="Help & Information" aria-expanded={helpOpen} title="Help & Information" onClick={() => setHelpOpen(value => !value)}>?</button>
          {helpOpen && <section className="help-popover" role="dialog" aria-label="Help & Information">
            <div className="help-popover-heading"><h2>Help & Information</h2><button className="help-close" type="button" aria-label="Close help" onClick={() => setHelpOpen(false)}>×</button></div>
            <p>Select or upload an area, choose a time period, then run analysis. Use the map to adjust the view; charts and map layers update when analysis completes.</p>
            
          </section>}
        </div>
        <a className="header-guide" href="https://docs.google.com/document/d/11uJXVzyp1X3YHjr-_PfxawMTfVlGvsKWOMcjBvXRuKQ/preview?tab=t.0" target="_blank" rel="noreferrer">Guide Book</a>
      </div>
    </header>
    <aside className="controls-panel" aria-label="Controls">
        <section className="step area-step"><h3><b>1</b> Select Area</h3>
          <div className="area-workflow">
          <div className="area-selection">
          <div className="area-draw-tools" role="group" aria-label="Choose area on map">
            <button className={draw.tool === "rectangle" ? "selected" : ""} aria-label="Rectangle" title="Draw a rectangular area" aria-pressed={draw.tool === "rectangle"} onClick={() => tool("rectangle")}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><rect x="4" y="5" width="16" height="14" rx="1" /></svg><span>Rectangle</span>
            </button>
            <button className={draw.tool === "polygon" ? "selected" : ""} aria-label="Polygon" title="Draw a polygon" aria-pressed={draw.tool === "polygon"} onClick={() => tool("polygon")}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m5 18 2-11 9-2 4 9-8 6-7-2Z" /></svg><span>Polygon</span>
            </button>
            <button aria-label="Use map view" title="Use the current map view as the area" onClick={useView}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3V6Z" /><path d="M9 3v15m6-12v15" /></svg><span>Map view</span>
            </button>
            <button aria-label="Upload area" title="Upload GeoJSON, KML, or zipped shapefile" onClick={() => fileInput.current?.click()}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 16V4m-4 4 4-4 4 4M5 14v5h14v-5" /></svg><span>Upload</span>
            </button>
          </div>
          <input ref={fileInput} className="file-input-hidden" type="file" accept=".geojson,.json,.kml,.zip" aria-label="Upload GeoJSON, KML or zipped shapefile" onChange={e => { onFile(e.target.files?.[0]); e.target.value = ""; }} />
          </div>
          <div className="area-actions" role="group" aria-label="Selected area actions">
            <button className="area-action-button" aria-label="Zoom to area" title="Zoom to area" disabled={!info} onClick={zoomAoi}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 5 5M8 10.5h5M10.5 8v5" /></svg>
              <span>Zoom to AOI</span>
            </button>
            <button className="area-action-button" aria-label="Reset view" title="Reset map view" onClick={() => map.current?.fitBounds([[cfg.region_bounds[1], cfg.region_bounds[0]], [cfg.region_bounds[3], cfg.region_bounds[2]]])}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 12a8 8 0 1 0 2.35-5.65L4 8.5" /><path d="M4 4v4.5h4.5" /></svg>
              <span>Reset view</span>
            </button>
            <button className="area-action-button" aria-label="Clear area" title="Clear area" disabled={!geom && !info} onClick={clear}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5" /></svg>
              <span>Clear area</span>
            </button>
          </div>
          </div>
        </section>
        <section className="step years-step"><h3><b>2</b> Time Period</h3>
          <div className="row year-selectors"><label className="field">From<select value={y0} onChange={e => { const v = Number(e.target.value); setY0(v); if (y1 !== "" && v > y1) setY1(v); }} disabled={!selectableYears.length}>{selectableYears.map(y => <option key={y}>{y}</option>)}</select></label>
            <label className="field">To<select value={y1} onChange={e => { const v = Number(e.target.value); setY1(v); if (y0 !== "" && v < y0) setY0(v); }} disabled={!selectableYears.length}>{selectableYears.map(y => <option key={y}>{y}</option>)}</select></label></div>
        </section>
        <section className="step analyse-step"><h3><b>3</b> Analysis</h3>
          <p className="analysis-products"> </p>
          <button className="primary block analysis-run-button" disabled={!canRun} onClick={run}>
            {!busy && <svg aria-hidden="true" viewBox="0 0 16 16"><path d="M5 3.5 12 8l-7 4.5v-9Z" /></svg>}
            {busy ? "Working…" : "Run analysis"}
          </button>
        </section>
        <section className="step download-step"><h3><b>4</b> Download</h3>
          <div className="download-options">
            {a?.status === "completed"
              ? <a className="download-link" href={`/api/analyses/${a.id}/download/monthly.csv`}>Monthly CSV</a>
              : <button className="download-link" disabled>Monthly CSV</button>}

            <button className="download-link" onClick={startExport} disabled={a?.status !== "completed" || ["queued", "running"].includes(a?.export?.status)}
              title={["queued", "running"].includes(a?.export?.status) ? "Preparing ZIP download" : "Download all results as a ZIP"}>
              {["queued", "running"].includes(a?.export?.status) ? `ZIP ${a.export.progress?.total ? `${a.export.progress.done}/${a.export.progress.total}` : "…"}` : a?.export?.status === "ready" ? "All (ZIP) ↓" : "All (ZIP)"}
            </button>
          </div>
        </section>
    </aside>
    <div className={`controls-statusbar${busy ? " is-busy" : ""}`} role={runErr || vegetationAnalysis?.status === "failed" || waterAnalysis?.status === "failed" || aoiErr || draw.error ? "alert" : "status"} aria-live="polite">
      {busy ? <>
        <div className="controls-progress" role="progressbar" aria-label="Analysis progress" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${pct}%` }} /></div>
        <span className="controls-status-message">{completedProducts.length ? `${completedProducts.join(" and ")} complete · ` : ""}{statusAnalysis?.status === "queued" ? "Starting analysis…" : pr?.label ? `${statusAnalysis.product === "water" ? "Surface Water" : "Vegetation"} · ${statusAnalysis.stage === "cache_check" ? "Checking cached data" : statusAnalysis.stage === "cache" ? "Preparing monthly products" : "Analyzing"} · ${pr.done}/${pr.total}` : "Starting analyses…"}{waitingProducts.length && statusAnalysis?.status !== "queued" ? ` · ${waitingProducts.join(" and ")} next` : ""}</span>
      </> : runErr ? <span className="controls-status-message is-error">{runErr}</span>
        : vegetationAnalysis?.status === "failed" || waterAnalysis?.status === "failed" || vegetationAnalysis?.status === "interrupted" || waterAnalysis?.status === "interrupted" ? <span className={`controls-status-message${vegetationAnalysis?.status === "failed" || waterAnalysis?.status === "failed" ? " is-error" : " is-warning"}`}>{vegetationAnalysis?.status === "failed" || vegetationAnalysis?.status === "interrupted" ? `Vegetation: ${vegetationAnalysis.error}` : `Surface Water: ${waterAnalysis?.error}`}</span>
          : a?.export?.error ? <span className="controls-status-message is-error">{a.export.error}</span>
            : draw.error || aoiErr ? <span className="controls-status-message is-error">{draw.error || aoiErr}</span>
              : !store?.ready ? <span className="controls-status-message is-warning">{store?.problem ?? "Analysis storage is unavailable."}</span>
                : draw.tool === "polygon" ? <span className="controls-status-message">{draw.vertices.length} vertices. Click to add; double-click or press Enter to finish; Esc cancels.</span>
                  : draw.tool === "rectangle" ? <span className="controls-status-message">Press and drag on the map.</span>
                    : store?.failed_months?.length ? <span className="controls-status-message is-warning">{store.failed_months.length} cell-month product(s) failed; retry the analysis to try again.</span>
                        : <span className="controls-status-message is-empty">&nbsp;</span>}
      {info?.area_km2 != null && <strong className="controls-status-area">AOI area: {Number(info.area_km2).toFixed(2)} km²</strong>}
    </div>
    <div className="body">
      <main ref={main} className={`main${showAnalysisPanel ? " has-results" : ""}`} style={{ "--analysis-panel-width": `${panelWidth}%` } as CSSProperties}>
        <div className="mapbox">
          <aside className="map-left-dock" aria-label="Map layers and legend">
            {layers && <section className="map-period-selector" aria-label="Map period">
              <label className="layer-period-label">
                <span>Map period</span>
                <select value={kind} onChange={event => { setPlaying(false); setKind(event.target.value); }} aria-label="Month, season, or year">
                  {KINDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
            </section>}
            {layers && <section className="layer-legend-panel vegetation-layer-legend" aria-label="Analysis layers">
              <div className="vegetation-legend-heading">
                <span className="layer-group-title muted layer-legend-title">Analysis layers</span>
                <button ref={opacityToggle} className="opacity-icon-toggle" type="button" aria-label="Analysis layer opacity" aria-expanded={showOpacity} title={`Layer opacity: ${Math.round(opacity * 100)}%`} onClick={() => setShowOpacity(value => !value)}>
                  <svg aria-hidden="true" viewBox="0 0 24 24"><defs><clipPath id="vegetation-opacity-icon-clip"><circle cx="12" cy="12" r="8.5" /></clipPath></defs><g clipPath="url(#vegetation-opacity-icon-clip)"><path d="M12 3.5v17m2.5-17v17m2.5-17v17m2.5-17v17m2.5-17v17" /></g><circle cx="12" cy="12" r="8.5" /></svg>
                </button>
                {showOpacity && <div ref={opacityPopover} className="opacity-popover" role="group" aria-label="Analysis layer opacity"><label htmlFor="layer-opacity-slider">Layer opacity <output>{Math.round(opacity * 100)}%</output></label><input id="layer-opacity-slider" type="range" min="0.2" max="1" step="0.05" value={opacity} onChange={event => setOpacity(Number(event.target.value))} /></div>}
              </div>
              {(mapDisplayMode === "timeline" ? vegetationOverlay : compareOverlays?.vegetation) && <div className="map-product-legend">
                <label><input type="checkbox" checked={vegetationVisible} onChange={event => setVegetationVisible(event.target.checked)} /><b>Vegetation</b></label>
                {vegetationVisible && mapDisplayMode === "timeline" && renderLegendContent(vegetationLegend)}
                {vegetationVisible && mapDisplayMode === "compare" && renderLegendContent(compareLegends?.vegetation?.left ?? compareLegends?.vegetation?.right)}
              </div>}
              {(mapDisplayMode === "timeline" ? waterOverlay : compareOverlays?.water) && <div className="map-product-legend water-map-legend">
                <label><input type="checkbox" checked={waterVisible} onChange={event => setWaterVisible(event.target.checked)} /><b>Surface Water</b></label>
                {waterVisible && mapDisplayMode === "timeline" && renderLegendContent(waterLegend)}
                {waterVisible && mapDisplayMode === "compare" && renderLegendContent(compareLegends?.water?.left ?? compareLegends?.water?.right)}
              </div>}
              {mapDisplayMode === "compare" && compareError && <span className="compare-error" role="alert">{compareError}</span>}
              {mapDisplayMode === "compare" && !compareLegends && !compareError && <span className="muted" role="status">Loading comparison maps…</span>}
              {ovErr && <span className="err" role="status">{ovErr}</span>}
            </section>}
            {/* Keep administrative boundaries last; new map layers belong above this section. */}
            <section className="layer-settings admin-boundary-settings" aria-label="Administrative boundaries">
              <label className="layer-group-title muted layer-legend-title"><input type="checkbox" checked={boundariesVisible} onChange={event => setBoundariesVisible(event.target.checked)} />Administrative Boundaries</label>
              {boundariesVisible && <div className="boundary-levels layer-legend" aria-label="Administrative boundaries legend">{BOUNDARY_LEVELS.map(level => { const s = BOUNDARY_STYLES[level]; return <div key={level}><i className="boundary-line" style={{ borderTop: `${s.width}px ${CSS_LINE_TYPES[s.lineType]} ${s.color}`, opacity: s.opacity }} />{s.label}</div>; })}</div>}
              {(boundaryBusy || boundaryMode === "loading") && <span className="muted" role="status">Loading administrative boundaries…</span>}{boundaryError && <span className="err" role="alert">{boundaryError}</span>}
            </section>
          </aside>
          <div className="map-canvas">
            <MapView nav={cfg.nav_bounds as Box} region={cfg.region_bounds as Box} basemap={basemap} aoi={geom}
              vegetationOverlay={mapDisplayMode === "timeline" && vegetationVisible && vegetationOverlay ? { ...vegetationOverlay, opacity } : null}
              waterOverlay={mapDisplayMode === "timeline" && waterVisible && waterOverlay ? { ...waterOverlay, opacity } : null}
              comparison={mapDisplayMode === "compare" && compareOverlays ? { position: comparePosition, layers: [
                ...(vegetationVisible && compareOverlays.vegetation ? [{ id: "vegetation", zIndex: 350, ...compareOverlays.vegetation }] : []),
                ...(waterVisible && compareOverlays.water ? [{ id: "water", zIndex: 355, ...compareOverlays.water }] : []),
              ].map(layer => ({ ...layer, left: layer.left && { ...layer.left, opacity }, right: layer.right && { ...layer.right, opacity } })) } : null}
              onComparisonPositionChange={setComparePosition} compareLeftPeriod={compareLeftPeriod} compareRightPeriod={compareRightPeriod}
              boundaryTiles={boundaryTileManifest} boundariesVisible={boundariesVisible} boundariesInteractive={draw.tool === "none"}
              onBoundaryTileError={message => setBoundaryError(message)} coverage={coverageVisible ? coverage : null} draw={draw} dispatch={dispatch}
              onMap={m => { map.current = m; setMapInstance(m); }} searchLocation={searchLocation} markerVisible={markerVisible} />
            <div className="float base-map-controls" aria-label="Base map settings">
              <button ref={basemapToggle} className="basemap-toggle" type="button" aria-label="Choose base map" aria-expanded={showBasemaps} title="Choose base map" onClick={() => { setShowOpacity(false); setShowBasemaps(value => !value); }}>
                <span className="basemap-icon">
                  <svg aria-hidden="true" viewBox="0 0 24 24" focusable="false">
                    <path d="m12 3 9 4.5-9 4.5-9-4.5L12 3Z" />
                    <path d="m3 12 9 4.5 9-4.5M3 16.5 12 21l9-4.5" />
                  </svg>
                </span>
              </button>
              {showBasemaps && <div ref={basemapPopover} className="basemap-popover" role="group" aria-label="Base map options">
                {cfg.basemaps.map((b: any) => <button key={b.id} type="button" className={b.id === basemapId ? "selected" : ""} aria-pressed={b.id === basemapId} onClick={() => { setBasemapId(b.id); setShowBasemaps(false); }}>{b.name}</button>)}
              </div>}
            </div>
            {layers && <div className={`float timeline-controls${mapDisplayMode === "compare" ? " is-slider" : ""}`} aria-label="Map period controls">
              <div className="map-mode-group"><span className="map-mode-name">{mapDisplayMode === "timeline" ? "Timelaps" : "Slider"}</span><button className={`map-mode-switch${mapDisplayMode === "compare" ? " is-slider" : ""}`} type="button" role="switch" aria-checked={mapDisplayMode === "compare"} aria-label="Switch between Timelaps and Slider" onClick={() => { setPlaying(false); setMapDisplayMode(value => value === "timeline" ? "compare" : "timeline"); }}><i aria-hidden="true" /></button></div>
              {mapDisplayMode === "compare" && <div className="comparison-period-selects">
                <label><span>Left</span><select value={compareLeftPeriod} onChange={event => setCompareLeftPeriod(event.target.value)} aria-label="Left comparison period">{options.map(option => <option key={option} value={option}>{option}</option>)}</select></label>
                <label><span>Right</span><select value={compareRightPeriod} onChange={event => setCompareRightPeriod(event.target.value)} aria-label="Right comparison period">{options.map(option => <option key={option} value={option}>{option}</option>)}</select></label>
              </div>}
              <button className="timeline-step" onClick={() => step(-1)} disabled={options.indexOf(sel) <= 0} aria-label="Previous frame">◀</button>
              <select value={sel} onChange={e => { setPlaying(false); setSel(e.target.value); }} aria-label="Period">{options.map(o => <option key={o}>{o}</option>)}</select>
              <button className="timeline-step" onClick={() => step(1)} disabled={options.indexOf(sel) >= options.length - 1} aria-label="Next frame">▶</button>
              <button className="timeline-play" onClick={togglePlayback} disabled={options.length < 2} aria-label={playing ? "Pause timeline" : "Play timeline"} title="Advance one map per second">{playing ? "❚❚ Pause" : "▶ Play"}</button>
            </div>}
          </div>
        </div>
        {showAnalysisPanel && <>
          <div className="analysis-resizer" role="separator" aria-label="Resize analysis panel" aria-orientation="vertical" aria-valuemin={22} aria-valuemax={65} aria-valuenow={Math.round(panelWidth)} tabIndex={0}
            onPointerDown={e => { if (window.matchMedia("(max-width: 900px)").matches) return; resizing.current = true; document.body.style.cursor = "col-resize"; document.body.style.userSelect = "none"; e.currentTarget.setPointerCapture(e.pointerId); }}
            onPointerMove={e => { if (resizing.current) resizePanel(e.clientX); }}
            onPointerUp={finishResize} onPointerCancel={finishResize} onLostPointerCapture={finishResize}
            onKeyDown={e => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); setPanelWidth(w => Math.max(22, Math.min(65, w + (e.key === "ArrowLeft" ? -2 : 2)))); } }} />
          <ResultsPanel a={vegetationAnalysis} waterAnalysis={waterAnalysis} activeProduct={analysisProduct} onProductChange={setAnalysisProduct}
            geometry={climateSelection?.geometry ?? geom} startYear={climateSelection?.startYear ?? y0} endYear={climateSelection?.endYear ?? y1} />
        </>}
      </main>
    </div>
    <WorkspaceStatusBar lastUpdated={store?.last_processed_at} view={mapView} downloadSummary={downloadStatus ? `${downloadStatus.text}${downloadStatus.detail ? ` · ${downloadStatus.detail}` : ""}` : undefined} coverageVisible={coverageVisible} coverageAggregated={!!coverage?.aggregated} onCoverageVisibleChange={setCoverageVisible} coverageMessage={coverageMessage} />
  </div>);
}
