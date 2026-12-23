import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { laneGeometry, layoutPeakLabels, peakMonth, rollingThreeMonth, scaleToUnit, CROP_SEASONS, analysisLane, DEFAULT_AGRI_SEASONS } from "./lib/water-cycle-seasons";
import { WaterCycleSeasonsChart, processWaterCycle } from "./components/WaterCycleSeasonsChart";

const N = null;
const RAIN = [1, 0, 3, 3, 7, 120, 299, 190, 192, 61, 9, 11];
const SM0 = [0.25, 0.24, 0.24, 0.24, 0.25, 0.34, 0.45, 0.44, 0.44, 0.36, 0.28, 0.27];
const SM1 = [0.28, 0.28, 0.28, 0.28, 0.28, 0.33, 0.45, 0.44, 0.45, 0.39, 0.32, 0.30];
const SM2 = [0.32, 0.31, 0.29, 0.28, 0.28, 0.29, 0.40, 0.45, 0.46, 0.43, 0.38, 0.34];
const GREEN = [2.01, 1.42, 1.38, 0.66, 0.24, 0.05, N, 6.54, 4.11, 1.81, 1.25, 2.48];
const WATER = [0.01, 0, 0, 0, 0, 0, N, N, N, 0.02, 0.01, 0.01];
const WELL = [-1.1, 0.3, -0.1, -0.2, -2.6, -0.2, 1.3, 0.2, 2.7, 2.6, 0.9, 1.7];
const months = RAIN.map((rain, i) => ({
  month: i, rain, sm0: SM0[i], sm1: SM1[i], sm2: SM2[i], sm_root: SM2[i], green_km2: GREEN[i], water_km2: WATER[i], well_level_m: WELL[i],
}));

describe("water-cycle seasons processing", () => {
  it("wraps the 3-month rolling mean and needs two of three months", () => {
    const r = rollingThreeMonth(RAIN);
    expect(r[0]).toBeCloseTo((11 + 1 + 0) / 3);
    expect(r[11]).toBeCloseTo((9 + 11 + 1) / 3);
    const w = rollingThreeMonth(WATER);
    expect(w.slice(6, 9)).toEqual([null, null, null]); // Jul–Sep: at most one month present
    expect(w[5]).toBe(0);
    expect(rollingThreeMonth(GREEN)[6]).toBeCloseTo((0.05 + 6.54) / 2);
  });

  it("scales each series 0–1 over its own range and finds the smoothed peak", () => {
    const scaled = scaleToUnit(rollingThreeMonth(RAIN))!;
    expect(Math.min(...(scaled as number[]))).toBe(0);
    expect(Math.max(...(scaled as number[]))).toBe(1);
    expect(peakMonth(rollingThreeMonth(RAIN))).toBe(7); // Jul–Sep window is the wettest
    expect(scaleToUnit([1, 1, 1])).toBeNull();
  });

  it("builds the soil band from the three layers and the line from 0–100 cm", () => {
    const { series, band } = processWaterCycle(months);
    expect(series.map(s => s.key)).toEqual(["rain", "sm_root", "green_km2", "water_km2", "well_level_m"]);
    expect(band!.every(b => b && b.lo <= b.hi)).toBe(true);
  });
});

describe("crops-only green cover", () => {
  const withCrops = months.map((m, i) => ({ ...m, crop_green_km2: GREEN[i] == null ? null : GREEN[i]! * (i > 8 || i < 3 ? 0.8 : 0.2) }));
  it("is its own series with its own legend entry, and is absent without crop data", () => {
    expect(processWaterCycle(withCrops).series.map(s => s.key)).toContain("crop_green_km2");
    const { unmount } = render(<WaterCycleSeasonsChart months={withCrops} />);
    expect(screen.getByText(/Green cover, all vegetation/)).toBeTruthy();
    expect(screen.getByText(/Green cover, crops only/)).toBeTruthy();
    unmount();
    render(<WaterCycleSeasonsChart months={months} />);
    expect(screen.queryByText(/crops only \(/)).toBeNull();
  });
});

describe("crop-season lanes", () => {
  it("switches stage halfway between months and wraps Rabi over the year end", () => {
    const kharif = laneGeometry(CROP_SEASONS[0]);
    expect(kharif.pieces).toEqual([{ stage: "sow", from: 6, to: 7.5 }, { stage: "harvest", from: 7.5, to: 9 }]);
    expect([kharif.start, kharif.end, kharif.wraps]).toEqual([6, 9, false]);
    const rabi = laneGeometry(CROP_SEASONS[1]);
    expect(rabi.pieces).toEqual([{ stage: "sow", from: 9, to: 11.5 }, { stage: "harvest", from: -0.5, to: 1 }]);
    expect([rabi.start, rabi.end, rabi.wraps]).toEqual([9, 1, true]);
    const zaid = laneGeometry(CROP_SEASONS[2]);
    expect(zaid.pieces).toEqual([{ stage: "sow", from: 2, to: 3 }, { stage: "harvest", from: 3, to: 5 }]);
  });

  it("aligns colliding peak labels right, centre, left", () => {
    const labels = layoutPeakLabels([{ month: 7, text: "Rain · Green peak" }, { month: 8, text: "Soil · Wells peak" }, { month: 9, text: "Water peak" }],
      m => 100 + m * 70, [0, 2000]);
    expect(labels.map(l => l.anchor)).toEqual(["end", "middle", "start"]);
  });

  it("re-checks collisions after aligning, so a left-aligned label cannot run into the next one", () => {
    const x = (m: number) => 74 + (m + 0.5) * 71;
    const labels = layoutPeakLabels([{ month: 7, text: "Rain · Soil · Green peak" }, { month: 8, text: "Water peak" }, { month: 9, text: "Wells peak" }], x, [4, 956]);
    const extent = (l: typeof labels[number]) => {
      const w = l.text.length * 6.4, cx = x(l.month);
      return l.anchor === "end" ? [cx - w, cx] : l.anchor === "start" ? [cx, cx + w] : [cx - w / 2, cx + w / 2];
    };
    const row0 = labels.filter(l => l.row === 0).map(extent);
    for (let i = 1; i < row0.length; i++) expect(row0[i][0]).toBeGreaterThanOrEqual(row0[i - 1][1]);
    expect(labels.map(l => l.anchor)).toEqual(["end", "middle", "start"]);
  });
});

describe("WaterCycleSeasonsChart", () => {
  it("renders lanes, legends and peak labels", () => {
    const { container } = render(<WaterCycleSeasonsChart months={months} />);
    for (const name of ["Kharif", "Rabi", "Zaid", "Sowing", "Harvest", "Continues", "Peak month", "High", "Low"]) {
      expect(screen.getAllByText(name).length).toBeGreaterThan(0);
    }
    expect(container.querySelectorAll(".report-wcs-continue")).toHaveLength(2);
    expect([...container.querySelectorAll(".report-wcs-peak")].some(t => /Rain/.test(t.textContent ?? ""))).toBe(true);
  });
});

describe("analysis-season lanes", () => {
  it("draws each season bold over its analysis months and the national timeline beyond it thin", () => {
    const [kharif, rabi, zaid] = CROP_SEASONS.map(season => analysisLane(season, DEFAULT_AGRI_SEASONS[season.key]));
    // whole months: Kharif from the start of June to the end of October; national window runs on into November
    expect([kharif.start, kharif.end, kharif.wraps]).toEqual([4.5, 9.5, false]);
    expect(kharif.bold.map(p => [p.stage, p.from, p.to])).toEqual([["sow", 4.5, 7.5], ["harvest", 7.5, 9.5]]);
    expect(kharif.thin).toEqual([{ from: 9.5, to: 10.5 }]);
    // Rabi Nov–Feb wraps the year end: sowing to December, harvest until Zaid starts; October sowing and the
    // national harvest on to June are thin overlaps
    expect([rabi.start, rabi.end, rabi.wraps]).toEqual([9.5, 1.5, true]);
    expect(rabi.bold.map(p => [p.stage, p.from, p.to])).toEqual([["sow", 9.5, 11.5], ["harvest", -0.5, 1.5]]);
    expect(rabi.thin).toEqual([{ from: 8.5, to: 9.5 }, { from: 1.5, to: 5.5 }]);
    // Zaid Mar–May: sowing and harvest half each; its June harvest overlaps Kharif
    expect([zaid.start, zaid.end]).toEqual([1.5, 4.5]);
    expect(zaid.bold.map(p => [p.stage, p.from, p.to])).toEqual([["sow", 1.5, 3], ["harvest", 3, 4.5]]);
    expect(zaid.thin).toEqual([{ from: 4.5, to: 5.5 }]);
    // the three seasons tile the year: each ends where the next starts
    expect([kharif.end, rabi.end, zaid.end]).toEqual([rabi.start, zaid.start, kharif.start]);
  });

  it("renders thin overlap lines and the season start and end keys", () => {
    const { container } = render(<WaterCycleSeasonsChart months={months} />);
    expect(container.querySelectorAll(".report-wcs-overlap")).toHaveLength(4);   // Kharif 1, Rabi 2, Zaid 1
    for (const name of ["Season start", "Season end", "National timeline beyond the Analysis Seasons (overlap)"]) expect(screen.getAllByText(name).length).toBeGreaterThan(0);
  });
});
