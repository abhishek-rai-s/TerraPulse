import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { Bar, BarChart, Cell, CartesianGrid, ComposedChart, ResponsiveContainer, XAxis, YAxis } from "recharts";
import Tooltip from "./ChartTooltip";
import { chartDecimalPlaces, chartNumber, chartTickNumber, chartXAxisLabel, chartYAxisLabel, fmtKm2, formatMeasurement } from "../lib/format";
import ClimatologyPanel from "./ClimatologyPanel";
import TerrainResults from "./TerrainResults";
import AreaProfilePanel from "./AreaProfilePanel";
import ExpandableChart from "./ExpandableChart";
import GroundwaterPanel from "./GroundwaterPanel";
import { MovingAverageLegend, MovingAverageLine, withThreeMonthAverage } from "./MovingAverage";
import type { GroundwaterMapData, GroundwaterRefresh } from "./GroundwaterPanel";
import type { ElevationLegend, SlopeLegend, WetnessLegend } from "./TerrainResults";
import type { RunoffNetwork } from "./MapView";

const tick = { fontSize: 11, fill: "#69756f" }; const grid = <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} />;
const MONTHLY_COVERAGE = {
  high: { label: ">90% AOI coverage", color: "#245c45" },
  partial: { label: "Some coverage (<90%)", color: "#d9c99d" },
  none: { label: "No valid observations", color: "#aeb7b1" },
};
const STATUS_REASON: Record<string, string> = {
  valid: "No vegetation detected.",
  partial: "No valid observations.",
  all_invalid: "Cloud/quality masked.",
  no_imagery: "No imagery.",
  failed: "Processing failed.",
  not_downloaded: "Not processed.",
};
const SEASON_COL: Record<string, string> = { WN: "#245c45", SM: "#27a69a", MO: "#6f9f72", PM: "#9ab78b" };
const ANNUAL_CATEGORIES = [
  { key: "no_season_km2", label: "No season", color: "#d9c99d" },
  { key: "single_season_km2", label: "Single season", color: "#c7dfa3" },
  { key: "double_seasons_km2", label: "Double seasons", color: "#8fbd68" },
  { key: "triple_seasons_km2", label: "Triple seasons", color: "#4b965e" },
  { key: "all_year_km2", label: "All year", color: "#185c3a" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
];
const WATER_INTENSITY = [

  { key: "intensity_0_km2", label: "No seasons", color: "#d9c99d" },
  { key: "intensity_1_km2", label: "Single season", color: "#c6dbef" },
  { key: "intensity_2_km2", label: "Double seasons", color: "#6baed6" },
  { key: "intensity_3_km2", label: "Triple seasons", color: "#2171b5" },
  { key: "intensity_4_km2", label: "All Year", color: "#08306b" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
];
const WATER_MONTHLY_COVERAGE = {
  high: { label: ">90% AOI coverage", color: "#075985" },
  partial: { label: "Some coverage (<90%)", color: "#38bdf8" },
  none: { label: "No valid observations", color: "#cbd5e1" },
};
const WATER_SEASON_COL: Record<string, string> = { WN: "#075985", SM: "#0284c7", MO: "#38bdf8", PM: "#7dd3fc" };
function intensityAxisProps(area: unknown) {
  if (typeof area !== "number" || !Number.isFinite(area) || area <= 0) return {};
  const ticks = [0, area / 4, area / 2, area * 3 / 4, area];
  const digits = chartDecimalPlaces(ticks);
  return {
    domain: [0, area] as [number, number],
    ticks,
    tickFormatter: (value: number) => chartNumber(value, digits),
  };
}

type AnnualTooltipProps = {
  active?: boolean;
  label?: string | number;
  payload?: Array<{ dataKey?: string | number; value?: number | null; payload?: Record<string, any> }>;
};

export function formatTooltipValue(value: number | null | undefined) {
  return value == null ? "—" : chartNumber(value);
}

export function monthlyCoverageStatus(observedPct: number | null | undefined) {
  if (observedPct == null || !Number.isFinite(observedPct) || observedPct <= 0) return MONTHLY_COVERAGE.none;
  return observedPct >= 90 ? MONTHLY_COVERAGE.high : MONTHLY_COVERAGE.partial;
}

function waterCoverageStatus(observedPct: number | null | undefined) {
  if (observedPct == null || !Number.isFinite(observedPct) || observedPct <= 0) return WATER_MONTHLY_COVERAGE.none;
  return observedPct >= 90 ? WATER_MONTHLY_COVERAGE.high : WATER_MONTHLY_COVERAGE.partial;
}

function IntensityTooltip({ active, label, payload = [], categories }: AnnualTooltipProps & { categories: typeof ANNUAL_CATEGORIES }) {
  if (!active || !payload.length) return null;
  const reason = payload.find(entry => entry.payload?.status_reason)?.payload?.status_reason;
  return (
    <div style={{ padding: "8px 10px", background: "#fff", border: "1px solid #cfd8d2", borderRadius: 6 }}>
      <div style={{ marginBottom: 4, fontWeight: 600 }}>{label}</div>
      {categories.map(category => {
        const value = payload.find(entry => entry.dataKey === category.key)?.value;
        return (
          <div key={category.key} style={{ color: category.color }}>
            {category.label}: {value == null ? "no data" : `${formatTooltipValue(Number(value))} km²`}
          </div>
        );
      })}
      {reason && <div>{reason}</div>}
    </div>
  );
}

export function AnnualTooltip(props: AnnualTooltipProps) {
  return <IntensityTooltip {...props} categories={ANNUAL_CATEGORIES} />;
}

export function AnnualWaterTooltip(props: AnnualTooltipProps) {
  return <IntensityTooltip {...props} categories={WATER_INTENSITY} />;
}

type ChartTooltipProps = {
  active?: boolean;
  label?: string | number;
  payload?: Array<{ value?: number | null; payload?: Record<string, any> }>;
};
type MonthlyAreaRow = { month: string; vegetation_km2?: number | null; water_km2?: number | null; observed_pct?: number | null };

function TooltipBox({ children }: { children: ReactNode }) {
  return <div className="missing-data-tooltip">
    {children}
  </div>;
}

function MonthlyAreaTooltip({ active, label, payload = [], product }: ChartTooltipProps & { product: "vegetation" | "water" }) {
  const month = payload[0]?.payload;
  if (!active || !month) return null;
  const reason = month.status === "valid" ? `No ${product} detected.` : STATUS_REASON[month.status] ?? `No ${product} observations.`;
  const area = month[`${product}_km2`];
  return <TooltipBox>
    <b>{label ?? month.month}</b>
    <div>{area == null ? reason : `${product === "water" ? "Water" : "Vegetation"} area: ${formatTooltipValue(area)} km²`}</div>
    {month.moving_average != null && <div>3-month moving average: {formatTooltipValue(month.moving_average)} km²</div>}
    <div>Valid observation coverage: {month.observed_pct == null ? "Unavailable" : `${formatTooltipValue(month.observed_pct)}%`}</div>
  </TooltipBox>;
}

export function MonthlyVegetationTooltip(props: ChartTooltipProps) {
  return <MonthlyAreaTooltip {...props} product="vegetation" />;
}

export function MonthlyWaterTooltip(props: ChartTooltipProps) {
  return <MonthlyAreaTooltip {...props} product="water" />;
}

function SeasonalAreaTooltip({ active, label, payload = [], product }: ChartTooltipProps & { product: "vegetation" | "water" }) {
  const season = payload[0]?.payload;
  if (!active || !season) return null;
  const area = season[`${product}_km2`];
  return <TooltipBox>
    <b>{label ?? season.label}</b>
    {area == null
      ? <div>No seasonal observations.</div>
      : <div>{product === "water" ? "Water" : "Vegetation"} area: {formatTooltipValue(area)} km²</div>}
  </TooltipBox>;
}

export function SeasonalVegetationTooltip(props: ChartTooltipProps) {
  return <SeasonalAreaTooltip {...props} product="vegetation" />;
}

export function SeasonalWaterTooltip(props: ChartTooltipProps) {
  return <SeasonalAreaTooltip {...props} product="water" />;
}

function MissingDataBarShape(props: any) {
  const { x, y, width, height, fill, payload, dataKey } = props;
  const sourceKey = typeof dataKey === "string" && dataKey.startsWith("chart_") ? dataKey.slice(6) : dataKey;
  const isMissing = payload?.[sourceKey] == null;
  if (isMissing) return <g>
    <circle cx={x + width / 2} cy={y} r="5" fill="#fff" stroke="#7b8780" strokeWidth="1.5" />
    <path d={`M${x + width / 2 - 2.5},${y}h5 M${x + width / 2},${y - 2.5}v5`} stroke="#7b8780" strokeWidth="1" />
  </g>;
  return <rect x={x} y={y} width={width} height={Math.max(0, height)} fill={fill} />;
}

const fmtPct = (v: number, total: number) => total > 0 ? ` (${formatMeasurement(v / total * 100, 1)}%)` : "";

function period(years: number[]) {
  if (!years.length) return "–";
  const unique = [...new Set(years)].sort((a, b) => a - b);
  return unique.length === 1 ? String(unique[0]) : `${unique[0]}–${unique[unique.length - 1]}`;
}

function coverageKpis(result: any, key: "vegetation_km2" | "water_km2", noun: string) {
  const total = Number(result?.aoi?.area_km2) || 0;
  const rows = (result?.seasonal ?? []).filter((s: any) => s[key] != null);
  const mean = (values: number[]) => values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
  const overall = mean(rows.map((s: any) => s[key]));
  const byYear = new Map<number, number[]>();
  const bySeason = new Map<string, number[]>();
  rows.forEach((s: any) => {
    byYear.set(Number(s.year), [...(byYear.get(Number(s.year)) ?? []), s[key]]);
    bySeason.set(s.season, [...(bySeason.get(s.season) ?? []), s[key]]);
  });
  const years = [...byYear.keys()].sort((x, y) => x - y);
  const base = years[0];
  const lastYear = new Date().getFullYear() - 1;
  const recent = [...years].reverse().find(y => y <= lastYear);
  const baseMean = base != null ? mean(byYear.get(base)!) : null;
  const recentMean = recent != null ? mean(byYear.get(recent)!) : null;
  const seasons = [...bySeason.entries()].map(([season, v]) => ({ season, mean: mean(v)! }));
  const max = seasons.reduce<any>((m, c) => !m || c.mean > m.mean ? c : m, null);
  const min = seasons.reduce<any>((m, c) => !m || c.mean < m.mean ? c : m, null);
  const area = (v: number) => `${fmtKm2(v)} km²${fmtPct(v, total)}`;
  const change = recentMean != null && baseMean != null && recent !== base ? recentMean - baseMean : null;
  return <div className="kpis">
    <div className="kpi"><b>{overall == null ? "–" : area(overall)}</b><span>Average Seasonal area under {noun} ({period(years)})</span></div>
    <div className="kpi"><b>{change == null ? "–" : `${change > 0 ? "+" : ""}${fmtKm2(change)} km²${baseMean ? ` · ${change > 0 ? "+" : ""}${formatMeasurement(change / baseMean * 100, 1)}%` : ""}`}</b><span>{recent != null && baseMean != null
      ? `${recent} vs base year ${base} (average ${area(baseMean)})`
      : `Annual ${noun} area change; requires two complete years`}</span></div>
    <div className="kpi"><b>{max ? area(max.mean) : "–"}</b><span>{max ? `Maximum coverage season: ${max.season}` : "Maximum coverage season"} (annual average)</span></div>
    <div className="kpi"><b>{min ? area(min.mean) : "–"}</b><span>{min ? `Minimum coverage season: ${min.season}` : "Minimum coverage season"} (annual average)</span></div>
  </div>;
}

function WaterResults({ result }: { result: any }) {
  const rows: MonthlyAreaRow[] = result.monthly ?? [];
  const monthly = withThreeMonthAverage(rows.map(row => ({ ...row, chart_water_km2: row.water_km2 ?? 0 })), row => row.water_km2);
  const seasonal = (result.seasonal ?? []).map((row: any) => ({
    ...row, label: `${row.year} ${row.season}`, chart_water_km2: row.water_km2 ?? 0,
  }));
  const annual = result.annual ?? [];
  return <div className="water-results">
    {coverageKpis(result, "water_km2", "water")}
    <ExpandableChart className="chartbox" title="Seasonal | Surface Water Area (km²)"><h4>Seasonal | Surface Water Area (km²)</h4>
      <div className="chart-expandable-plot" style={{ height: 210 }}><ResponsiveContainer><BarChart data={seasonal}>{grid}
        <XAxis dataKey="label" tick={tick} minTickGap={18} height={45} label={chartXAxisLabel("Year-Season")} /><YAxis tick={tick} width={85} tickFormatter={value => chartTickNumber(Number(value))} label={chartYAxisLabel("Water area (km²)")} /><Tooltip content={<SeasonalWaterTooltip />} />
        <Bar dataKey="chart_water_km2" name="Water km²" shape={<MissingDataBarShape />}>
          {seasonal.map((row: any, index: number) => <Cell key={`${row.label}-${index}`} fill={WATER_SEASON_COL[row.season]} />)}
        </Bar>
      </BarChart></ResponsiveContainer></div>
      <div className="muted" style={{ fontSize: 11 }}>Seasonal Definitions: Winter (WN: Jan–Feb), Summer (SM: Mar–May), Monsoon (MO: Jun–Sep), and Post-Monsoon (PM: Oct–Dec).</div>
    </ExpandableChart>
    <ExpandableChart className="chartbox" title="Annual | Surface Water Intensity Area (km²)"><h4>Annual | Surface Water Intensity Area (km²)</h4>
      <div className="chart-expandable-plot" style={{ height: 230 }}><ResponsiveContainer><BarChart data={annual}>{grid}
        <XAxis dataKey="year" tick={tick} height={45} label={chartXAxisLabel("Year")} /><YAxis tick={tick} width={85} tickFormatter={value => chartNumber(Number(value))} label={chartYAxisLabel("Area (km²)")} {...intensityAxisProps(result.aoi?.area_km2)} /><Tooltip content={<AnnualWaterTooltip />} />
        {WATER_INTENSITY.map(item => <Bar key={item.key} dataKey={item.key} name={item.label} fill={item.color} stackId="intensity" />)}
      </BarChart></ResponsiveContainer></div>
      <div className="annual-legend" aria-label="Annual water intensity legend"  style ={{ display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap", fontSize: 11, marginBottom: 4}}>
        {WATER_INTENSITY.map(item => <span key={item.key}><i style={{ background: item.color }} />{item.label}</span>)}
      </div>
      <div className="muted" style={{ fontSize: 11 }}>Bars show the full analysed area in km².</div>
    </ExpandableChart>
    <ExpandableChart className="chartbox" title="Monthly | Surface Water Area (km²)"><h4>Monthly | Surface Water Area (km²)</h4>
      <div className="chart-expandable-plot" style={{ height: 210 }}><ResponsiveContainer><ComposedChart data={monthly}>{grid}
        <XAxis dataKey="month" tick={{ fontSize: 10, fill: "#69756f" }} minTickGap={18} height={45} label={chartXAxisLabel("Year-Month")} />
        <YAxis tick={tick} width={85} tickFormatter={value => chartTickNumber(Number(value))} label={chartYAxisLabel("Water area (km²)")} /><Tooltip content={<MonthlyWaterTooltip />} />
        <Bar dataKey="chart_water_km2" name="Water km²" shape={<MissingDataBarShape />}>
          {monthly.map(row => <Cell key={row.month} fill={waterCoverageStatus(row.observed_pct).color} />)}
        </Bar>
        <MovingAverageLine />
      </ComposedChart></ResponsiveContainer></div>
      <div className="muted water-chart-legend">{Object.values(WATER_MONTHLY_COVERAGE).map(item =>
        <span key={item.label}><i style={{ background: item.color }} />{item.label}</span>)}</div>
      <MovingAverageLegend />
    </ExpandableChart>
    <div className="climate-method"><b>Source</b><p>Monthly water Mask is calculated based on water probability and observation frequency from <a href="https://developers.google.com/earth-engine/datasets/catalog/GOOGLE_DYNAMICWORLD_V1" target="_blank" rel="noopener noreferrer">Google Dynamic World V1</a>. This is a rule-based vegetation indicator, not a validated land-cover map.</p></div>
  </div>;
}

export default function ResultsPanel({ a, waterAnalysis, terrainAnalysis, areaProfileAnalysis, areaProfileYear, selectedAreaProfileClass, onAreaProfileClassChange, slopeLegend, elevationLegend, wetnessLegend, runoff, runoffStatus, onTerrainAnalysisChange, onTerrainThresholdsChanged, onGroundwaterMapDataChange, groundwaterRefresh, groundwaterEnabled = true, activeProduct = "vegetation", onProductChange, aoiName, geometry = null, startYear = "", endYear = "", runId }: {
  a: any;
  waterAnalysis?: any;
  terrainAnalysis?: any;
  areaProfileAnalysis?: any;
  areaProfileYear?: number;
  selectedAreaProfileClass?: number | null;
  onAreaProfileClassChange?: (code: number | null) => void;
  slopeLegend?: SlopeLegend | null;
  elevationLegend?: ElevationLegend | null;
  wetnessLegend?: WetnessLegend | null;
  runoff?: RunoffNetwork | null;
  runoffStatus?: "idle" | "starting" | "loading" | "queued" | "ready" | "error";
  onTerrainAnalysisChange?: (analysis: any) => void;
  onTerrainThresholdsChanged?: () => void;
  onGroundwaterMapDataChange?: (value: GroundwaterMapData | null) => void;
  groundwaterRefresh?: GroundwaterRefresh | null;
  groundwaterEnabled?: boolean;
  activeProduct?: "vegetation" | "water";
  onProductChange?: (product: "vegetation" | "water") => void;
  aoiName?: string;
  geometry?: any;
  startYear?: number | "";
  endYear?: number | "";
  runId?: string;
}) {
  const [tab, setTab] = useState<"summary" | "analysis" | "climatology" | "terrain" | "area_profile" | "groundwater">("summary");
  const headerRef = useRef<HTMLDivElement>(null);
  const [headerHeight, setHeaderHeight] = useState(0);
  useEffect(() => {
    const header = headerRef.current;
    if (!header) return;
    const measure = () => setHeaderHeight(header.getBoundingClientRect().height);
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(header);
    window.addEventListener("resize", measure);
    return () => { observer?.disconnect(); window.removeEventListener("resize", measure); };
  }, []);
  useEffect(() => {
    if (!groundwaterEnabled && tab === "groundwater") setTab("summary");
  }, [groundwaterEnabled, tab]);
  const [localProduct, setLocalProduct] = useState<"vegetation" | "water">("vegetation");
  const selectedProduct = onProductChange ? activeProduct : localProduct;
  const selectProduct = (product: "vegetation" | "water") => {
    setLocalProduct(product);
    onProductChange?.(product);
  };
  const activeAnalysis = selectedProduct === "water" ? waterAnalysis : a;
  const r = activeAnalysis?.result;
  const seasonal = (r?.seasonal ?? []).map((s: any) => ({ ...s, label: `${s.year} ${s.season}`, chart_vegetation_km2: s.vegetation_km2 ?? 0 }));
  const rows: MonthlyAreaRow[] = r?.monthly ?? [];
  const monthly = withThreeMonthAverage(rows.map(row => ({ ...row, chart_vegetation_km2: row.vegetation_km2 ?? 0 })), row => row.vegetation_km2);
  return (<section className="results" aria-label="Results" style={{ "--results-header-height": `${headerHeight}px` } as CSSProperties}>
    <div className="res-head" ref={headerRef}>
      <h3>{tab === "analysis" ? `${selectedProduct === "water" ? "Surface Water" : "Vegetation"}${aoiName ? ` · ${aoiName}` : ""}` : tab === "summary" ? "Summary" : tab === "terrain" ? "Terrain" : tab === "area_profile" ? `Site Profile${aoiName ? ` · ${aoiName}` : ""}` : tab === "groundwater" ? `Groundwater${aoiName ? ` · ${aoiName}` : ""}` : "Climatology"}</h3>
      <span className="sp" style={{ flex: 1 }} />
      <div className="results-tabs" role="tablist" aria-label="Analysis panel sections">
        <button role="tab" aria-selected={tab === "summary"} className={tab === "summary" ? "selected" : ""} onClick={() => setTab("summary")}>Summary</button>
        <button role="tab" aria-selected={tab === "area_profile"} className={tab === "area_profile" ? "selected" : ""} disabled={!areaProfileAnalysis?.result} onClick={() => setTab("area_profile")}>Site Profile</button>
        <button role="tab" aria-selected={tab === "climatology"} className={tab === "climatology" ? "selected" : ""} onClick={() => setTab("climatology")}>Climatology</button>
        <button role="tab" aria-selected={tab === "terrain"} className={tab === "terrain" ? "selected" : ""} disabled={!terrainAnalysis} onClick={() => setTab("terrain")}>Terrain</button>
        <button role="tab" aria-selected={tab === "analysis" && selectedProduct === "vegetation"} className={tab === "analysis" && selectedProduct === "vegetation" ? "selected" : ""} disabled={!a?.result} onClick={() => { selectProduct("vegetation"); setTab("analysis"); }}>Vegetation</button>
        <button role="tab" aria-selected={tab === "analysis" && selectedProduct === "water"} className={tab === "analysis" && selectedProduct === "water" ? "selected" : ""} disabled={!waterAnalysis?.result} onClick={() => { selectProduct("water"); setTab("analysis"); }}>Surface Water</button>
        <button role="tab" aria-selected={tab === "groundwater"} className={tab === "groundwater" ? "selected" : ""} disabled={!groundwaterEnabled} onClick={() => setTab("groundwater")}>Groundwater</button>
      </div>
    </div>
    {tab === "summary" ? <div className="summary-report"><h4>Summary report</h4><p>A summary report for the selected area and time period will be shown here [Work in Progress].</p></div>
      : tab === "climatology" ? null
        : tab === "groundwater" ? groundwaterEnabled ? <GroundwaterPanel geometry={geometry} startYear={startYear} endYear={endYear} refresh={groundwaterRefresh} onMapDataChange={onGroundwaterMapDataChange} /> : null
        : tab === "area_profile" ? areaProfileAnalysis?.result ? <AreaProfilePanel result={areaProfileAnalysis.result}
          year={areaProfileYear ?? areaProfileAnalysis.result.years[areaProfileAnalysis.result.years.length - 1]}
          selectedClass={selectedAreaProfileClass ?? null}
          onSelectClass={code => onAreaProfileClassChange?.(code)}
          /> : null
        : tab === "terrain" ? terrainAnalysis ? <TerrainResults analysis={terrainAnalysis}
          slopeLegend={slopeLegend}
          elevationLegend={elevationLegend}
          wetnessLegend={wetnessLegend}
          runoff={runoff}
          runoffStatus={runoffStatus}
          onAnalysisChange={value => onTerrainAnalysisChange?.(value)}
          onThresholdsChanged={() => onTerrainThresholdsChanged?.()} /> : null
          : selectedProduct === "water" ? r ? <WaterResults result={r} /> : null : r ? <>
    {coverageKpis(r, "vegetation_km2", "vegetation")}
    <ExpandableChart className="chartbox" title="Seasonal | Area under Vegetation (km²)"><h4>Seasonal | Area under Vegetation (km²)</h4>
      <div className="chart-expandable-plot" style={{ height: 220 }}><ResponsiveContainer><BarChart data={seasonal}>{grid}<XAxis dataKey="label" tick={tick} minTickGap={18} height={45} label={chartXAxisLabel("Year-Season")} /><YAxis tick={tick} width={85} tickFormatter={value => chartTickNumber(Number(value))} label={chartYAxisLabel("Vegetation area (km²)")} /><Tooltip content={<SeasonalVegetationTooltip />} />
        <Bar dataKey="chart_vegetation_km2" name="Vegetation km²" shape={<MissingDataBarShape />}>{seasonal.map((s: any, i: number) => <Cell key={i} fill={SEASON_COL[s.season]} />)}</Bar></BarChart></ResponsiveContainer></div>
      <div className="muted" style={{ fontSize: 11 }}>Seasonal Definitions: Winter (WN: Jan–Feb), Summer (SM: Mar–May), Monsoon (MO: Jun–Sep), and Post-Monsoon (PM: Oct–Dec)</div></ExpandableChart>
    <ExpandableChart className="chartbox" title="Annual | vegetation Intensity Area (km²)"><h4>Annual | vegetation Intensity Area (km²)</h4>
      <div className="chart-expandable-plot" style={{ height: 260 }}><ResponsiveContainer><BarChart data={r.annual} reverseStackOrder={false}>{grid}<XAxis dataKey="year" tick={tick} height={45} label={chartXAxisLabel("Year")} /><YAxis tick={tick} width={85} tickFormatter={value => chartNumber(Number(value))} label={chartYAxisLabel("Area (km²)")} {...intensityAxisProps(r.aoi?.area_km2)} /><Tooltip content={<AnnualTooltip />} />
        {ANNUAL_CATEGORIES.map(category => <Bar key={category.key} dataKey={category.key} name={category.label} fill={category.color} stackId="seasons" />)}
      </BarChart></ResponsiveContainer></div>
      <div className="annual-legend" aria-label="Annual category order" style ={{ display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap", fontSize: 11, marginBottom: 4}}>
        {ANNUAL_CATEGORIES.map(category => <span key={category.key}><i style={{ background: category.color }} />{category.label}</span>)}
      </div>
      <div className="muted" style={{ fontSize: 11 }}>Bars show the full analysed area in km².</div></ExpandableChart>
    <ExpandableChart className="chartbox" title="Monthly | Area under Vegetation (km²)"><h4>Monthly | Area under Vegetation (km²)</h4>
      <div className="chart-expandable-plot" style={{ height: 200 }}><ResponsiveContainer><ComposedChart data={monthly}>{grid}<XAxis dataKey="month" tick={{ fontSize: 10, fill: "#69756f" }} minTickGap={18} height={45} label={chartXAxisLabel("Year-Month")} /><YAxis tick={tick} width={85} tickFormatter={value => chartTickNumber(Number(value))} label={chartYAxisLabel("Vegetation area (km²)")} />
        <Tooltip content={<MonthlyVegetationTooltip />} />
        <Bar dataKey="chart_vegetation_km2" name="Vegetation km²" shape={<MissingDataBarShape />}>{monthly.map(m => <Cell key={m.month} fill={monthlyCoverageStatus(m.observed_pct).color} />)}</Bar>
        <MovingAverageLine />
      </ComposedChart></ResponsiveContainer></div>
      <div className="muted" style={{ fontSize: 11,textAlign: "center" }}>{Object.values(MONTHLY_COVERAGE).map(s => <span key={s.label} style={{ marginRight: 10, whiteSpace: "nowrap" }}><span aria-hidden="true" style={{ display: "inline-block", width: 9, height: 9, borderRadius: "50%", background: s.color, marginRight: 4 }} />{s.label}</span>)}</div>
      <MovingAverageLegend />
      </ExpandableChart>
    <div className="climate-method vegetation-method"><b>Source</b><p><a href="https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S2_SR_HARMONIZED" target="_blank" rel="noreferrer">Sentinel-2 Level-2A</a> surface-reflectance imagery (red/B4 and near-infrared/B8 bands), accessed through Google Earth Engine. <br /><br />Monthly NDVI is cloud-masked using the Sentinel-2 Scene Classification Layer and classified using the configured vegetation thresholds. This is a rule-based vegetation indicator, not a validated land-cover map.</p></div>
    </> : <div className="climate-placeholder"><h4>Analysis results</h4><p>Run the vegetation analysis to view its charts. Climatology can be used independently.</p></div>}
    <div hidden={tab !== "climatology"}><ClimatologyPanel geometry={geometry} startYear={startYear} endYear={endYear} runId={runId} /></div>
  </section>);
}
