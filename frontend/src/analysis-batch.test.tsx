import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useEffect } from "react";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import type { CatchmentFeature, Overlay, RunoffFeature, TerrainOverlay } from "./components/MapView";

const mocks = vi.hoisted(() => ({
  phase: 0,
  finished: false,
  releaseWater: null as null | ((value: unknown) => void),
  releaseCatchment: null as null | ((value: unknown) => void),
  releaseProfilePoint: null as null | ((value: unknown) => void),
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public http: number) { super(message); }
  },
  catchmentCalls: 0,
  post: vi.fn(),
  get: vi.fn(),
  preview: vi.fn(),
  areaProfilePreview: vi.fn(),
  terrainPreview: vi.fn(),
  upload: vi.fn(),
  map: {
    fitBounds: vi.fn(), invalidateSize: vi.fn(), on: vi.fn(), off: vi.fn(),
    getCenter: () => ({ lat: 27, lng: 75 }),
    getBounds: () => ({
      getSouthWest: () => ({ lat: 26, lng: 74, distanceTo: () => 1 }),
      getNorthEast: () => ({ lat: 28, lng: 76, distanceTo: () => 1 }),
      getWest: () => 74, getSouth: () => 26, getEast: () => 76, getNorth: () => 28,
    }),
  },
}));
vi.mock("./api", () => ({
  get: mocks.get, post: mocks.post, upload: mocks.upload, preview: mocks.preview,
  terrainPreview: mocks.terrainPreview, areaProfilePreview: mocks.areaProfilePreview, searchPlaces: vi.fn(), ApiError: mocks.ApiError,
}));
vi.mock("./components/MapView", () => ({
  default: ({ vegetationOverlay, waterOverlay, areaProfileOverlay, comparison, terrainOverlays, catchment, runoffVisible, onSelectRunoff, onClearRunoff, onAreaProfileClick, onMap }: {
    vegetationOverlay: Overlay | null; waterOverlay: Overlay | null; terrainOverlays: TerrainOverlay[];
    areaProfileOverlay?: Overlay | null; comparison?: { layers: Array<{ id: string; left: Overlay | null; right: Overlay | null }> } | null;
    catchment?: CatchmentFeature | null; runoffVisible?: boolean; onSelectRunoff?: (feature: RunoffFeature) => void; onClearRunoff?: () => void;
    onAreaProfileClick?: (point: { lat: number; lng: number }) => void;
    onMap: (map: typeof mocks.map) => void;
  }) => {
    useEffect(() => { onMap(mocks.map); }, []);
    return <div data-testid="map-layers" data-vegetation={!!vegetationOverlay} data-water={!!waterOverlay}
      data-terrain={terrainOverlays.some(layer => layer.id === "elevation_m")}
      data-profile={!!areaProfileOverlay}
      data-profile-compare={comparison?.layers.some(layer => layer.id === "area_profile" && !!layer.left && !!layer.right) ?? false}
      data-wetness={terrainOverlays.some(layer => layer.id === "twi_class" && layer.visible)}
      data-catchment={runoffVisible ? catchment?.properties.feature_id ?? "none" : "none"}
      data-hillshade-visible={terrainOverlays.some(layer => layer.id === "hillshade" && layer.visible)}
      data-hillshade-opacity={terrainOverlays.find(layer => layer.id === "hillshade")?.overlay.opacity}>
      {[1, 2].map(n => <button key={n} onClick={() => onSelectRunoff?.({
        type: "Feature", geometry: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] },
        properties: { id: `segment-${n}`, downstream_index: n, contributing_area_km2: 1, length_km: 1, aoi_length_km: 1 },
      })}>Select test corridor {n}</button>)}
      <button onClick={onClearRunoff}>Click outside corridors</button>
      <button onClick={() => onAreaProfileClick?.({ lat: 27, lng: 75 })}>Identify inside</button>
      <button onClick={() => onAreaProfileClick?.({ lat: 0, lng: 0 })}>Identify outside</button>
      <button onClick={() => onAreaProfileClick?.({ lat: 0, lng: 1 })}>Identify invalid</button>
    </div>;
  },
}));
vi.mock("./components/ResultsPanel", () => ({ default: ({ wetnessLegend, runoff, runId, selectedAreaProfileClass }: {
  wetnessLegend?: { items: Array<{ label: string; color: string | null }> } | null;
  runoff?: { longest_corridor?: { aoi_length_km: number } | null } | null;
  runId?: string;
  selectedAreaProfileClass?: number | null;
}) => <section className="results" data-testid="results-panel" data-run-id={runId}><div data-testid="wetness-chart-legend">{wetnessLegend?.items[0]?.color ?? "missing"}</div>
  <div data-testid="runoff-summary">{runoff?.longest_corridor?.aoi_length_km ?? "missing"}</div>
  <div data-testid="profile-selection">{selectedAreaProfileClass ?? "none"}</div></section> }));
vi.mock("./components/WorkspaceStatusBar", () => ({ default: ({ coverageVisible, onCoverageVisibleChange }: {
  coverageVisible: boolean; onCoverageVisibleChange: (visible: boolean) => void;
}) => <label><input type="checkbox" role="switch" checked={coverageVisible}
  onChange={event => onCoverageVisibleChange(event.target.checked)} />Data coverage</label> }));

describe("ordered analysis batch", () => {
  it("shows each completed product without waiting for another preview", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    const legend = { type: "ramp", unit: "m", min: 0, max: 1, stops: [[0, "#000000"], [1, "#ffffff"]] };
    const image = { url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend };
    mocks.phase = 0;
    mocks.finished = false;
    mocks.catchmentCalls = 0;
    mocks.map.fitBounds.mockClear();
    mocks.map.invalidateSize.mockClear();
    mocks.releaseCatchment = null;
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.post.mockImplementation(async (path: string) => {
      if (path === "/api/analysis-batches") return { id: "batch-1", run_id: "RUN_20261124_001" };
      if (path === "/api/run-logs/RUN_20261124_001/response-received") return { response_recorded: true };
      if (path === "/api/run-logs/RUN_20261124_001/displayed") return { display_recorded: true };
      if (path === "/api/terrain/analyses/t/runoff") return { job_id: "r-new" };
      if (path === "/api/terrain/analyses/t/runoff/r-new/catchment") {
        mocks.catchmentCalls++;
        if (mocks.catchmentCalls === 1) return new Promise(resolve => { mocks.releaseCatchment = resolve; });
        return { type: "Feature", geometry: { type: "Polygon", coordinates: [] },
          properties: { feature_id: "segment-2", downstream_index: 2, area_km2: 3, aoi_area_km2: 2,
            aoi_share_pct: 20, mean_elevation_m: 120, mean_slope_degrees: 3, upstream_corridors: 1,
            raster_edge_clipped: false, natural_boundary: null, clipped_boundary: null,
            full_corridor: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] } } };
      }
      throw new Error(`Unexpected POST ${path}`);
    });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true } };
      if (path === "/api/analysis-batches/batch-1") return {
        id: "batch-1", run_id: "RUN_20261124_001", status: mocks.finished ? "completed" : "running",
        step: mocks.finished ? 5 : mocks.phase ? 4 : 2, sequence_version: 2, terrain_id: "t",
        runoff_id: "r", vegetation_id: "v", water_id: mocks.phase ? "w" : null,
        area_profile_id: "p", errors: [], last_error: null,
      };
      if (path === "/api/terrain/analyses/t") return { id: "t", product: "terrain", status: "completed", result: { summary: {} } };
      if (path === "/api/terrain/analyses/t/layers") return { layers: [
        { id: "elevation_m", label: "Elevation" }, { id: "twi", label: "TWI" },
        { id: "twi_class", label: "Wetness class" }, { id: "hillshade", label: "Hillshade" },
      ] };
      if (path === "/api/terrain/analyses/t/runoff/r") return { status: "completed", result: {
        type: "FeatureCollection", threshold_km2: 1, threshold_method: "context_p90_v1", features: [],
        network_method: "longest_branch_aoi_v1",
        confluences: [],
        longest_corridor: { aoi_length_km: 99, upstream_aoi_area_km2: 1 },
        contributing_area_distribution: { binning: "linear_v1", min: 1, max: 1, count: 1, mean: 1, q1: 1, median: 1, q3: 1, p90: 1,
          bins: [{ start: 1, end: 1, count: 1 }] },
      } };
      if (path === "/api/terrain/analyses/t/runoff/r-new") return { status: "completed", result: {
        type: "FeatureCollection", threshold_km2: 1, threshold_method: "context_p90_v1", features: [],
        network_method: "longest_branch_aoi_v1",
        confluences: [],
        corridor_length_distribution: { binning: "log_length_v1", length_basis: "aoi_length_km",
          corridor_count: 0, min_length_km: null, max_length_km: null,
          min_catchment_area_km2: null, max_catchment_area_km2: null, bins: [] },
        contributing_area_distribution: { binning: "log_v1", min: 1, max: 1, count: 1, mean: 1, q1: 1, median: 1, q3: 1, p90: 1,
          bins: [{ start: 1, end: 1, count: 1 }] },
        longest_corridor: { aoi_length_km: 2, upstream_aoi_area_km2: 1 },
      } };
      if (path === "/api/analyses/v") return { id: "v", product: "vegetation", status: mocks.phase ? "completed" : "running", result: mocks.phase ? {} : null };
      if (path === "/api/analyses/w") return { id: "w", product: "water", status: "completed", result: {} };
      if (path === "/api/area-profiles/p") return { id: "p", product: "area_profile", status: "completed", result: { years: [2020, 2021, 2025] } };
      if (path.includes("/class-at-point")) {
        if (path.includes("lon=0")) throw new mocks.ApiError("outside_aoi", "outside", 422);
        if (path.includes("lon=1")) throw new mocks.ApiError("invalid_point", "Cached raster is invalid", 422);
        return new Promise(resolve => { mocks.releaseProfilePoint = resolve; });
      }
      if (path.endsWith("/layers")) return { months: ["2020-01", "2021-01"], seasons: [], years: [2020, 2021] };
      throw new Error(`Unexpected GET ${path}`);
    });
    mocks.terrainPreview.mockImplementation(async (_id: string, layer: string) => layer === "twi_class"
      ? { ...image, legend: { type: "classes", items: [{ label: "High", color: "#2171b5" }] } } : image);
    mocks.preview.mockImplementation((id: string) => id === "w"
      ? new Promise(resolve => { mocks.releaseWater = resolve; }) : Promise.resolve(image));
    mocks.areaProfilePreview.mockResolvedValue(image);

    const view = render(<App />);
    const boundsSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(0, 0, 600, 400));
    await screen.findByRole("button", { name: "Run analysis" });
    const header = view.container.querySelector("header")!;
    expect(within(header).getAllByRole("img").map(image => image.getAttribute("alt"))).toEqual(["Sattva logo", "TerraPulse logo"]);
    expect(within(header).queryByRole("link", { name: "Guide Book" })).toBeNull();
    const help = within(header).getByRole("button", { name: "Help & Information" });
    fireEvent.click(help);
    const helpDialog = within(header).getByRole("dialog", { name: "Help & Information" });
    expect(within(helpDialog).getByRole("link", { name: "Guide Book" }).getAttribute("href"))
      .toContain("docs.google.com/document/");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(within(header).queryByRole("dialog", { name: "Help & Information" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    const coverage = screen.getByRole("switch", { name: "Data coverage" }) as HTMLInputElement;
    expect(coverage.checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    expect(coverage.checked).toBe(false);
    expect(mocks.map.fitBounds).not.toHaveBeenCalled();
    await screen.findByRole("progressbar", { name: "Analysis progress (estimated by step)" });
    await screen.findByRole("checkbox", { name: "Elevation (m)" }, { timeout: 5000 });
    const landCover = await screen.findByRole("checkbox", { name: "Annual Land cover" }, { timeout: 5000 });
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2025, null));
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(1);
    expect(mocks.map.fitBounds).toHaveBeenCalledWith([[27, 75], [27.01, 75.01]], { padding: [40, 40] });
    expect(screen.getByTestId("results-panel").getAttribute("data-run-id")).toBe("RUN_20261124_001");
    expect(screen.getByRole("region", { name: "Administrative boundaries" })).toBeTruthy();
    expect(screen.getByText(/Terrain · 1\/4 steps finished · Next: Vegetation, Surface Water/)).toBeTruthy();
    expect(screen.queryByText("Terrain (GEM-15)")).toBeNull();
    expect(screen.getByTestId("map-layers").getAttribute("data-terrain")).toBe("true");
    const hillshade = screen.getByRole("checkbox", { name: "Hillshade" });
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-visible")).toBe("false");
    fireEvent.click(hillshade);
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-visible")).toBe("true");
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-opacity")).toBe("1");
    const wetnessToggle = screen.getByRole("checkbox", { name: "Potential Water Accumulation" });
    expect(screen.queryByRole("combobox", { name: "Potential Water Accumulation display" })).toBeNull();
    expect(mocks.terrainPreview).toHaveBeenCalledWith("t", "twi_class");
    expect(mocks.terrainPreview).not.toHaveBeenCalledWith("t", "twi");
    expect(screen.getByTestId("wetness-chart-legend").textContent).toBe("#2171b5");
    await waitFor(() => expect(screen.getByTestId("runoff-summary").textContent).toBe("2"));
    expect(screen.queryByRole("checkbox", { name: "P90 Runoff Paths" })).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Potential Runoff Corridors" }));
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 1" }));
    await waitFor(() => expect(mocks.releaseCatchment).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 2" }));
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2"));
    mocks.releaseCatchment!({ type: "Feature", geometry: { type: "Polygon", coordinates: [] },
      properties: { feature_id: "segment-1", downstream_index: 1, area_km2: 1, aoi_area_km2: 0.5 } });
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2"));
    expect(mocks.post).toHaveBeenLastCalledWith("/api/terrain/analyses/t/runoff/r-new/catchment", { feature_id: "segment-2" });
    expect(screen.queryByRole("checkbox", { name: "Show contributing area" })).toBeNull();
    const showRunoff = screen.getByRole("checkbox", { name: "Potential Runoff Corridors" });
    fireEvent.click(showRunoff);
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("none");
    fireEvent.click(showRunoff);
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2");
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 2" }));
    await waitFor(() => expect(mocks.catchmentCalls).toBe(3));
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2"));
    fireEvent.click(screen.getByRole("button", { name: "Click outside corridors" }));
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("none");
    mocks.post.mockResolvedValueOnce({ type: "Feature", geometry: { type: "Polygon", coordinates: [] },
      properties: { feature_id: "segment-1", downstream_index: 1, area_km2: 1 } });
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 1" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Catchment area within the AOI is unavailable");
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("none");
    fireEvent.click(screen.getByRole("button", { name: "Click outside corridors" }));
    expect(screen.getByTestId("map-layers").getAttribute("data-wetness")).toBe("false");
    fireEvent.click(wetnessToggle);
    expect(screen.getByText("High")).toBeTruthy();
    expect(screen.getByTestId("map-layers").getAttribute("data-wetness")).toBe("true");
    fireEvent.click(wetnessToggle);
    expect(screen.getByTestId("map-layers").getAttribute("data-wetness")).toBe("false");
    expect(screen.queryByRole("checkbox", { name: /Vegetation/ })).toBeNull();

    mocks.phase = 1;
    await screen.findByRole("checkbox", { name: "Vegetation (m)" }, { timeout: 5000 });
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    expect((screen.getByRole("combobox", { name: "Period" }) as HTMLSelectElement).value).toBe("2025");
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Surface Water · 3\/4 steps finished/)).toBeTruthy();
    expect(screen.getByTestId("map-layers").getAttribute("data-vegetation")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "Analysis layer opacity" }));
    fireEvent.change(screen.getByRole("slider", { name: /Layer opacity/ }), { target: { value: "0.5" } });
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-opacity")).toBe("1");
    expect(screen.queryByRole("checkbox", { name: "Surface Water (m)" })).toBeNull();
    await waitFor(() => expect(mocks.releaseWater).toBeTruthy());
    mocks.releaseWater!(image);
    await screen.findByRole("checkbox", { name: "Surface Water (m)" });
    expect(screen.getByTestId("map-layers").getAttribute("data-water")).toBe("false");
    expect(screen.queryByRole("button", { name: "Run Area Profile" })).toBeNull();
    fireEvent.click(landCover);
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    fireEvent.change(screen.getByRole("combobox", { name: "Month, season, or year" }), { target: { value: "class" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2020-01" } });
    expect(screen.getByTestId("map-layers").getAttribute("data-profile")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "Play timeline" }));
    fireEvent.click(landCover);
    expect(screen.getByRole("button", { name: "Play timeline" })).toBeTruthy();
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    expect((screen.getByRole("combobox", { name: "Period" }) as HTMLSelectElement).value).toBe("2025");
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2021" } });
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2021, null));
    fireEvent.click(screen.getByRole("button", { name: "Identify inside" }));
    await waitFor(() => expect(mocks.releaseProfilePoint).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Identify outside" }));
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("none"));
    fireEvent.click(screen.getByRole("button", { name: "Identify invalid" }));
    expect(await screen.findAllByText("Cached raster is invalid")).not.toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Identify outside" }));
    await waitFor(() => expect(screen.queryByText("Cached raster is invalid")).toBeNull());
    mocks.releaseProfilePoint!({ code: 1, class_name: "Water", year: 2021 });
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("none"));
    expect(screen.queryByText("outside")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Identify inside" }));
    await waitFor(() => expect(mocks.releaseProfilePoint).toBeTruthy());
    mocks.releaseProfilePoint!({ code: 1, class_name: "Water", year: 2021 });
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("1"));
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2021, 1));
    fireEvent.click(screen.getByRole("button", { name: "Identify outside" }));
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("none"));
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2020" } });
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2020, null));
    mocks.preview.mockResolvedValue(image);
    fireEvent.click(screen.getByRole("switch", { name: "Switch between Timelaps and Slider" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Left comparison period" }), { target: { value: "2020" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Right comparison period" }), { target: { value: "2021" } });
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-profile-compare")).toBe("true"));
    fireEvent.change(screen.getByRole("combobox", { name: "Month, season, or year" }), { target: { value: "class" } });
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("class");
    fireEvent.click(landCover);
    fireEvent.click(landCover);
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    expect((screen.getByRole("combobox", { name: "Right comparison period" }) as HTMLSelectElement).value).toBe("2025");
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-profile-compare")).toBe("true"));
    mocks.finished = true;
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith(
      "/api/run-logs/RUN_20261124_001/displayed",
      expect.objectContaining({
        click_to_display_seconds: expect.any(Number),
        frontend_render_seconds: expect.any(Number),
      }),
    ), { timeout: 3000 });
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Zoom to area" }));
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(2);
    expect(mocks.post.mock.calls.map(call => call[0])).toEqual(["/api/analysis-batches",
      "/api/run-logs/RUN_20261124_001/response-received", "/api/terrain/analyses/t/runoff",
      "/api/terrain/analyses/t/runoff/r-new/catchment", "/api/terrain/analyses/t/runoff/r-new/catchment",
      "/api/terrain/analyses/t/runoff/r-new/catchment",
      "/api/terrain/analyses/t/runoff/r-new/catchment",
      "/api/run-logs/RUN_20261124_001/displayed"]);
    boundsSpy.mockRestore();
    view.unmount();
  }, 10000);

  it("uses the latest available land-cover year when 2025 is absent", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    const image = { url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend: null };
    mocks.areaProfilePreview.mockClear();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.post.mockImplementation(async (path: string) => {
      if (path === "/api/analysis-batches") return { id: "fallback", run_id: "RUN_FALLBACK" };
      if (path.startsWith("/api/run-logs/")) return {};
      throw new Error(`Unexpected POST ${path}`);
    });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true } };
      if (path === "/api/analysis-batches/fallback") return {
        id: "fallback", run_id: "RUN_FALLBACK", status: "completed", step: 5, sequence_version: 2,
        terrain_id: null, runoff_id: null, vegetation_id: "v", water_id: null, area_profile_id: "p",
        errors: [], last_error: null,
      };
      if (path === "/api/analyses/v") return { id: "v", product: "vegetation", status: "completed", result: {} };
      if (path === "/api/area-profiles/p") return { id: "p", status: "completed", result: { years: [2020, 2021] } };
      if (path === "/api/analyses/v/layers") return { months: ["2026-01"], seasons: [], years: [2020, 2021, 2026] };
      throw new Error(`Unexpected GET ${path}`);
    });
    mocks.preview.mockResolvedValue(image);
    mocks.areaProfilePreview.mockResolvedValue(image);
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await screen.findByRole("checkbox", { name: "Annual Land cover" }, { timeout: 5000 });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "Period" }) as HTMLSelectElement).value).toBe("2021"));
    expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2021, null);
    view.unmount();
  }, 10000);
});
