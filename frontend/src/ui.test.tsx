import { describe, it, expect } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import StatusChip from "./components/StatusChip";
import WorkspaceStatusBar from "./components/WorkspaceStatusBar";
import ResultsPanel, { AnnualTooltip, MonthlyVegetationTooltip, SeasonalVegetationTooltip, formatTooltipValue } from "./components/ResultsPanel";
import { comparisonImageClipPercent, comparisonPositionFromClientX } from "./components/MapView";
import { comparisonLeftCandidates, findAvailablePeriod, previousYearPeriod } from "./lib/comparison";
import { fmtEta, fmtKm2, storeChip } from "./lib/format";
import { get, searchPlaces, preview, ApiError } from "./api";
import { vi } from "vitest";

describe("status chip (honest data status)", () => {
  it("explains missing data", () => { const c = storeChip({ ready: false, problem: "Run bootstrap" }); expect(c.tone).toBe("err"); expect(c.detail).toMatch(/bootstrap/); });
  it("shows live download progress with ETA", () => {
    const c = storeChip({ ready: false, active_run: { kind: "bootstrap", current: "2019-07", done: 45, total: 118, eta_seconds: 5400 } });
    expect(c.tone).toBe("busy"); expect(c.text).toContain("2019-07"); expect(c.text).toContain("45/118"); expect(c.detail).toBe("ETA 1 h 30 min");
  });
  it("is ok only when everything is downloaded and the last run was clean", () => {
    const ok = storeChip({ ready: true, latest_month: "2026-09", months_done: 117, months_expected: 117, last_processed_at: "2026-10-01T00:00:00Z", failed_months: [], last_run: { status: "completed" } }); expect(ok.tone).toBe("ok");
    expect(storeChip({ ready: true, latest_month: "2026-09", months_done: 100, months_expected: 117, failed_months: [] }).tone).toBe("warn");
    expect(storeChip({ ready: true, latest_month: "2026-09", months_done: 117, months_expected: 117, failed_months: ["2020-03"] }).tone).toBe("warn");
    expect(storeChip({ ready: true, latest_month: "x", months_done: 1, months_expected: 1, failed_months: [], last_run: { status: "aborted" } }).detail).toMatch(/problems/);
  });
  it("renders", () => { render(<StatusChip store={{ ready: false, problem: "p" }} />); expect(screen.getByRole("status").textContent).toContain("No data yet"); });
});
describe("workspace dataset status", () => {
  it("provides a coverage switch and year-count legend", () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ datasets: [] }) })));
    const onChange = vi.fn();
    const view = render(<WorkspaceStatusBar lastUpdated={null} view={null} coverageVisible onCoverageVisibleChange={onChange} />);
    expect(screen.getByRole("switch", { name: "Data coverage" })).toBeTruthy();
    expect(screen.getByText("1 year")).toBeTruthy();
    expect(screen.getByText("2–3")).toBeTruthy();
    expect(screen.getByText("4–6")).toBeTruthy();
    expect(screen.getByText("7+")).toBeTruthy();
    fireEvent.click(screen.getByRole("switch", { name: "Data coverage" }));
    expect(onChange).toHaveBeenCalledWith(false);
    view.unmount();
  });

  it("shows real dataset metadata in a dismissible two-column popover", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      json: async () => ({ datasets: [{ id: "sentinel-2-l2a", name: "Sentinel-2 L2A", latest_data: "2026-09-28" }] }),
    })));
    render(<WorkspaceStatusBar lastUpdated="2026-10-26T12:00:00Z" view={{ widthKm: 50, heightKm: 50, lat: 26.4931, lon: 75.5736 }} />);
    expect(screen.getByText(/Last updated:/).textContent).toContain("Oct 26, 2026");
    await waitFor(() => expect(screen.getByRole("button", { name: "Datasets (1)" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Datasets (1)" }));
    await waitFor(() => expect(screen.getByText("Sep 28, 2026")).toBeTruthy());
    expect(screen.getByRole("columnheader", { name: "Dataset" })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Latest data" })).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Datasets and latest data" }).querySelector(".dataset-table-scroll table")).toBeTruthy();
    expect(screen.queryByText(/resolution/i)).toBeNull();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Datasets and latest data" })).toBeNull());
  });
});
describe("analysis results charts", () => {
  it("opens Climatology first and shows the vegetation charts when selected", () => {
    const analysis = {
      id: "test",
      result: {
        aoi: { area_km2: 2, clipped_to_region: false },
        coverage: { months_with_data: 2, months_expected: 4 },
        monthly: [
          { month: "2020-01", status: "valid", vegetation_km2: 1, observed_pct: 100 },
          { month: "2020-02", status: "no_imagery", vegetation_km2: null, observed_pct: 0,
            status_reason: "No imagery was published for this month." },
        ],
        seasonal: [
          { year: 2020, season: "WN", vegetation_km2: 1, completeness_pct: 100 },
          { year: 2020, season: "SM", vegetation_km2: null, completeness_pct: 0,
            status_reason: "No imagery was published for this period." },
        ],
        annual: [{ year: 2020, vegetation_seasons_mean: 1, no_season_km2: 0, single_season_km2: 1,
          double_seasons_km2: 0, triple_seasons_km2: 0, all_year_km2: 0, no_data_km2: 1 }],
      },
    };
    render(<ResultsPanel a={analysis} />);
    expect(screen.getByRole("tab", { name: "Climatology" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tab", { name: "Summary" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Rainfall" })).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Summary" }));
    expect(screen.getByRole("heading", { name: "Summary report" })).toBeTruthy();
    expect(screen.queryByText(/WIP/i)).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Climatology" }));
    fireEvent.click(screen.getByRole("tab", { name: "Vegetation" }));
    expect(screen.getByRole("heading", { name: "Monthly | Area under Vegetation (km²)" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Seasonal | Area under Vegetation (km²)" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Annual | vegetation Intensity Area (km²)" })).toBeTruthy();
    expect(screen.getByText(/Sentinel-2 Level-2A/)).toBeTruthy();
    expect(screen.getByText(/Monthly NDVI is cloud-masked/)).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Vegetation" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Climatology" })).toBeTruthy();
    expect(screen.getByLabelText("Annual category order").textContent).toBe("No seasonSingle seasonDouble seasonsTriple seasonsAll yearNo data");
    
  });
  it("shows annual tooltip values in legend order with category names", () => {
    render(<AnnualTooltip active label={2020} payload={[
      { dataKey: "all_year_km2", value: 5 },
      { dataKey: "single_season_km2", value: 2 },
      { dataKey: "no_season_km2", value: 1 },
      { dataKey: "triple_seasons_km2", value: 4 },
      { dataKey: "double_seasons_km2", value: 3 },
      { dataKey: "no_data_km2", value: 6, payload: { status_reason: "Imagery has not been downloaded for this period." } },
    ]} />);
    const tooltip = screen.getByText("2020").parentElement!;
    expect(tooltip.textContent).toBe("2020No season: 1.00 km²Single season: 2.00 km²Double seasons: 3.00 km²Triple seasons: 4.00 km²All year: 5.00 km²No data: 6.00 km²Imagery has not been downloaded for this period.");
    expect(tooltip.textContent).not.toContain("Area:");
  });
  it("explains missing imagery and download status in monthly and seasonal chart tooltips", () => {
    const monthly = render(<MonthlyVegetationTooltip active label="2020-02" payload={[{ value: 0, payload: {
      month: "2020-02", status: "no_imagery", vegetation_km2: null, observed_pct: 0,
      status_reason: "No imagery was published for this month.",
    } }]} />);
    expect(monthly.container.textContent).toContain("No imagery.");
    expect(monthly.container.querySelector(".missing-data-tooltip")).toBeTruthy();
    monthly.unmount();
    const seasonal = render(<SeasonalVegetationTooltip active label="2020 SM" payload={[{ value: 0, payload: {
      label: "2020 SM", vegetation_km2: null, status_reason: "Imagery has not been downloaded for this period.",
    } }]} />);
    expect(seasonal.container.textContent).toContain("No seasonal observations.");
    expect(seasonal.container.querySelector(".missing-data-tooltip")).toBeTruthy();
  });
  it("formats chart hover values to two decimal places", () => {
    expect(formatTooltipValue(1.236)).toBe("1.24");
    expect(formatTooltipValue(1)).toBe("1.00");
    expect(formatTooltipValue(null)).toBe("—");
  });
});
describe("formatters", () => {
  it("eta", () => { expect(fmtEta(null)).toBe("–"); expect(fmtEta(30)).toBe("<1 min"); expect(fmtEta(600)).toBe("10 min"); expect(fmtEta(7260)).toBe("2 h 1 min"); });
  it("km2", () => { expect(fmtKm2(null)).toBe("–"); expect(fmtKm2(2494.9)).toBe("2495"); expect(fmtKm2(12.345)).toBe("12.3"); expect(fmtKm2(0.5)).toBe("0.50"); });
});
describe("api client", () => {
  it("searches place names through the backend geocoder", async () => {
    const results = [{ name: "Sample place", lat: 25, lon: 75, inside_region: true }];
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ results }) }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(searchPlaces("Sample place & town")).resolves.toEqual({ results });
    expect(fetchMock).toHaveBeenCalledWith("/api/geocode?q=Sample%20place%20%26%20town");
  });
  it("reads the preview legend from the backend X-Legend header", async () => {
    const legend = { title: "Monthly Vegetation", type: "classes", items: [] };
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:preview") });
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      blob: async () => new Blob(),
      headers: { get: (name: string) => name === "X-Bounds" ? "[[1,2],[3,4]]" : name === "X-Legend" ? JSON.stringify(legend) : null },
    })));
    await expect(preview("analysis-id", "class:2026-09")).resolves.toMatchObject({
      url: "blob:preview",
      bounds: [[1, 2], [3, 4]],
      legend,
    });
  });
  describe("map comparison divider", () => {
    it("calculates image clipping from the image's current on-screen bounds", () => {
      expect(comparisonImageClipPercent(300, { left: 0, width: 600 } as DOMRect)).toBe(50);
      expect(comparisonImageClipPercent(300, { left: -30, width: 600 } as DOMRect)).toBeCloseTo(55);
      expect(comparisonImageClipPercent(300, { left: 30, width: 600 } as DOMRect)).toBeCloseTo(45);
    });
    describe("comparison period defaults", () => {
      it("matches the same month or season from the previous year first", () => {
        expect(previousYearPeriod("season", "2026-kharif")).toBe("2025-kharif");
        expect(previousYearPeriod("class", "2026-09")).toBe("2025-09");
        expect(comparisonLeftCandidates("season", ["2025-kharif", "2025-rabi", "2026-kharif"], "2026-kharif"))
          .toEqual(["2025-kharif", "2025-rabi"]);
      });
      it("falls back to the nearest earlier listed period when the previous-year match is unavailable", () => {
        expect(comparisonLeftCandidates("annual", ["2023", "2025", "2026"], "2026")).toEqual(["2025", "2023"]);
      });
      it("selects the first available timeline period from newest to oldest", async () => {
        const available = new Set(["2025-11", "2025-09"]);
        await expect(findAvailablePeriod(["2026-01", "2025-12", "2025-11", "2025-10"], async period => available.has(period)))
          .resolves.toBe("2025-11");
      });
    });
    it("clamps image clipping when the divider is outside the image", () => {
      expect(comparisonImageClipPercent(300, { left: -400, width: 600 } as DOMRect)).toBe(100);
      expect(comparisonImageClipPercent(300, { left: 400, width: 600 } as DOMRect)).toBe(0);
    });
    it("calculates slider position relative to the Leaflet map bounds", () => {
      const mapBounds = { left: 210, width: 600 } as DOMRect;
      expect(comparisonPositionFromClientX(510, mapBounds)).toBe(50);
      expect(comparisonPositionFromClientX(210, mapBounds)).toBe(0);
      expect(comparisonPositionFromClientX(900, mapBounds)).toBe(100);
    });
    it("uses a safe midpoint when the map has no measurable width", () => {
      expect(comparisonPositionFromClientX(100, { left: 0, width: 0 } as DOMRect)).toBe(50);
    });
  });
  it("surfaces structured server errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 422, json: async () => ({ detail: { code: "invalid_aoi", message: "Polygon is invalid" } }) })));
    await expect(get("/x")).rejects.toMatchObject({ code: "invalid_aoi", message: "Polygon is invalid", http: 422 });
  });
  it("summarises validation errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 422, json: async () => ({ detail: [{ loc: ["body", "start_year"], msg: "bad" }] }) })));
    await expect(get("/x")).rejects.toThrow(/start_year bad/);
  });
  it("handles non-JSON failures", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 502, json: async () => { throw new Error("html"); } })));
    await expect(get("/x")).rejects.toBeInstanceOf(ApiError);
  });
});
