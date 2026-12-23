import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import CroplandPanel from "./components/CroplandPanel";
import { agriSeasonPeriod } from "./components/SummaryReport";

const crops = {
  calendar: {
    annual: [{ year: 2023, cropland_km2: 10, no_season_km2: 2, single_season_km2: 5, double_seasons_km2: 3 }],
    summary: { has_cropland: true },
  },
  agricultural: {
    annual: [
      { year: 2022, label: "2022-23", cropland_km2: 12, kharif_only_km2: 6, kharif_rabi_km2: 4, no_crop_km2: 2 },
      { year: 2023, label: "2023-24", cropland_km2: 10, kharif_only_km2: 5, kharif_rabi_km2: 3, rabi_zaid_km2: 1, no_crop_km2: 1 },
    ],
    summary: {
      has_cropland: true, map_year: 2023, map_label: "2023-24", cropland_km2: 10,
      kharif_km2: 8, kharif_pct: 80, rabi_km2: 4, rabi_pct: 40, zaid_km2: 1, zaid_pct: 10,
      seasons: { kharif: [6, 7, 8, 9, 10], rabi: [11, 12, 1, 2], zaid: [3, 4, 5] },
      change: { start_label: "2022-23", end_label: "2023-24", start_cropland_km2: 12, cropland_km2: -2, multi_season_km2: 0 },
    },
  },
};

describe("Cropland panel", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows cropland and change cards, one card per crop season, and both crop charts", async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify(crops), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetch);
    render(<CroplandPanel vegetationId="veg" areaProfileId="area" />);
    await waitFor(() => expect(screen.getByText(/Cropland area, agricultural year 2023-24/)).toBeTruthy());
    expect(fetch).toHaveBeenCalledWith("/api/analyses/veg/crop?area_profile_id=area");
    expect(screen.getByText(/Cropland change, 2022-23 to 2023-24/)).toBeTruthy();
    expect(screen.getByText("−2.00 km² · -16.7%")).toBeTruthy();
    expect(screen.getByText(/Kharif \(Jun–Oct\) cropped area/)).toBeTruthy();
    expect(screen.getByText(/Rabi \(Nov–Feb\) cropped area/)).toBeTruthy();
    expect(screen.getByText(/Zaid \(Mar–May\) cropped area/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Agricultural year | Crop season combinations (km²)" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Annual | Crop intensity by vegetated seasons (km²)" })).toBeTruthy();
    expect(screen.getByText(/2023-24 is June 2023 to May 2024/)).toBeTruthy();
  });

  it("asks for a site profile when there is no land cover", () => {
    render(<CroplandPanel vegetationId="veg" />);
    expect(screen.getByText(/Run vegetation together with Site Profile/)).toBeTruthy();
  });
});

describe("agricultural season periods", () => {
  it("names the months and years of each season", () => {
    expect(agriSeasonPeriod(2023, [6, 7, 8, 9, 10], 6)).toBe("June–October 2023");
    expect(agriSeasonPeriod(2023, [11, 12, 1, 2], 6)).toBe("November 2023–February 2024");
    expect(agriSeasonPeriod(2023, [3, 4, 5], 6)).toBe("March–May 2024");
  });
});
