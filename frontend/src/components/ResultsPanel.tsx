import { useState, type ReactNode } from "react";
import { Bar, BarChart, Cell, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmtKm2 } from "../lib/format";
import ClimatologyPanel from "./ClimatologyPanel";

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
type AnnualTooltipProps = {
  active?: boolean;
  label?: string | number;
  payload?: Array<{ dataKey?: string | number; value?: number | null; payload?: Record<string, any> }>;
};

export function formatTooltipValue(value: number | null | undefined) {
  return value == null ? "—" : value.toFixed(2);
}

export function monthlyCoverageStatus(observedPct: number | null | undefined) {
  if (observedPct == null || !Number.isFinite(observedPct) || observedPct <= 0) return MONTHLY_COVERAGE.none;
  return observedPct >= 90 ? MONTHLY_COVERAGE.high : MONTHLY_COVERAGE.partial;
}

function waterCoverageStatus(observedPct: number | null | undefined) {
  if (observedPct == null || !Number.isFinite(observedPct) || observedPct <= 0) return WATER_MONTHLY_COVERAGE.none;
  return observedPct >= 90 ? WATER_MONTHLY_COVERAGE.high : WATER_MONTHLY_COVERAGE.partial;
}

export function AnnualTooltip({ active, label, payload = [] }: AnnualTooltipProps) {
  if (!active || !payload.length) return null;
  const reason = payload.find(entry => entry.payload?.status_reason)?.payload?.status_reason;
  return (
    <div style={{ padding: "8px 10px", background: "#fff", border: "1px solid #cfd8d2", borderRadius: 6 }}>
      <div style={{ marginBottom: 4, fontWeight: 600 }}>{label}</div>
      {ANNUAL_CATEGORIES.map(category => {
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

type ChartTooltipProps = {
  active?: boolean;
  label?: string | number;
  payload?: Array<{ value?: number | null; payload?: Record<string, any> }>;
};

function TooltipBox({ children }: { children: ReactNode }) {
  return <div className="missing-data-tooltip">
    {children}
  </div>;
}

export function MonthlyVegetationTooltip({ active, label, payload = [] }: ChartTooltipProps) {
  const month = payload[0]?.payload;
  if (!active || !month) return null;
  const reason = STATUS_REASON[month.status] ?? "No vegetation observations.";
  return <TooltipBox>
    <b>{label ?? month.month}</b>
    <div>{month.vegetation_km2 == null ? reason : `Vegetation area: ${formatTooltipValue(month.vegetation_km2)} km²`}</div>
    <div>Valid observation coverage: {month.observed_pct == null ? "Unavailable" : `${formatTooltipValue(month.observed_pct)}%`}</div>
  </TooltipBox>;
}

export function SeasonalVegetationTooltip({ active, label, payload = [] }: ChartTooltipProps) {
  const season = payload[0]?.payload;
  if (!active || !season) return null;
  return <TooltipBox>
    <b>{label ?? season.label}</b>
    {season.vegetation_km2 == null
      ? <div>No seasonal observations.</div>
      : <div>Vegetation area: {formatTooltipValue(season.vegetation_km2)} km²</div>}
  </TooltipBox>;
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

function WaterResults({ result }: { result: any }) {
  const monthly = (result.monthly ?? []).map((row: any) => ({ ...row, chart_water_km2: row.water_km2 ?? 0 }));
  const seasonal = (result.seasonal ?? []).map((row: any) => ({
    ...row, label: `${row.year} ${row.season}`, chart_water_km2: row.water_km2 ?? 0,
  }));
  const annual = result.annual ?? [];
  const withData = monthly.filter((row: any) => row.water_km2 != null);
  const latest = withData[withData.length - 1];
  const mean = withData.length ? withData.reduce((sum: number, row: any) => sum + row.water_km2, 0) / withData.length : null;
  const meanProbability = withData.filter((row: any) => row.mean_water_probability != null);
  const probability = meanProbability.length
    ? meanProbability.reduce((sum: number, row: any) => sum + row.mean_water_probability, 0) / meanProbability.length
    : null;
  return <div className="water-results">
    <div className="kpis">
      <div className="kpi"><b>{latest ? `${fmtKm2(latest.water_km2)} km²` : "–"}</b><span>Latest monthly water area</span></div>
      <div className="kpi"><b>{mean == null ? "–" : `${fmtKm2(mean)} km²`}</b><span>Mean monthly water area</span></div>
      <div className="kpi"><b>{probability == null ? "–" : `${(probability * 100).toFixed(1)}%`}</b><span>Mean monthly water probability</span></div>
      <div className="kpi"><b>{latest?.water_pct == null ? "–" : `${latest.water_pct.toFixed(1)}%`}</b><span>Valid AOI area classified as water in latest month</span></div>
    </div>
    <div className="chartbox"><h4>Seasonal | Surface Water Area (km²)</h4>
      <div style={{ height: 210 }}><ResponsiveContainer><BarChart data={seasonal}>{grid}
        <XAxis dataKey="label" tick={tick} minTickGap={18} /><YAxis tick={tick} width={42} /><Tooltip />
        <Bar dataKey="chart_water_km2" name="Water km²" shape={<MissingDataBarShape />}>
          {seasonal.map((row: any, index: number) => <Cell key={`${row.label}-${index}`} fill={WATER_SEASON_COL[row.season]} />)}
        </Bar>
      </BarChart></ResponsiveContainer></div>
      <div className="muted" style={{ fontSize: 11 }}>A season is classified only when it meets the configured valid-month coverage threshold.</div>
    </div>
    <div className="chartbox"><h4>Annual | Surface Water Intensity Area (km²)</h4>
      <div style={{ height: 230 }}><ResponsiveContainer><BarChart data={annual}>{grid}
        <XAxis dataKey="year" tick={tick} /><YAxis tick={tick} width={42} /><Tooltip />
        {WATER_INTENSITY.map(item => <Bar key={item.key} dataKey={item.key} name={item.label} fill={item.color} stackId="intensity" />)}
      </BarChart></ResponsiveContainer></div>
      <div className="annual-legend" aria-label="Annual water intensity legend"  style ={{ display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap", fontSize: 11, marginBottom: 4}}>
        {WATER_INTENSITY.map(item => <span key={item.key}><i style={{ background: item.color }} />{item.label}</span>)}
      </div>
      <div className="muted" style={{ fontSize: 11 }}>Bars show the full analysed area in km².</div>
    </div>
    <div className="chartbox"><h4>Monthly | Surface Water Area (km²)</h4>
      <div style={{ height: 210 }}><ResponsiveContainer><BarChart data={monthly}>{grid}
        <XAxis dataKey="month" tick={{ fontSize: 10, fill: "#69756f" }} minTickGap={18} />
        <YAxis tick={tick} width={42} /><Tooltip />
        <Bar dataKey="chart_water_km2" name="Water km²" shape={<MissingDataBarShape />}>
          {monthly.map((row: any) => <Cell key={row.month} fill={waterCoverageStatus(row.observed_pct).color} />)}
        </Bar>
      </BarChart></ResponsiveContainer></div>
      <div className="muted water-chart-legend">{Object.values(WATER_MONTHLY_COVERAGE).map(item =>
        <span key={item.label}><i style={{ background: item.color }} />{item.label}</span>)}</div>
    </div>
    <div className="climate-method"><b>Source</b><p>Monthly water Mask is calculated based on water probability and observation frequency from <a href="https://developers.google.com/earth-engine/datasets/catalog/GOOGLE_DYNAMICWORLD_V1" target="_blank" rel="noopener noreferrer">Google Dynamic World V1</a>. This is a rule-based vegetation indicator, not a validated land-cover map.</p></div>
  </div>;
}

export default function ResultsPanel({ a, waterAnalysis, activeProduct = "vegetation", onProductChange, aoiName, geometry = null, startYear = "", endYear = "" }: {
  a: any;
  waterAnalysis?: any;
  activeProduct?: "vegetation" | "water";
  onProductChange?: (product: "vegetation" | "water") => void;
  aoiName?: string;
  geometry?: any;
  startYear?: number | "";
  endYear?: number | "";
}) {
  const [tab, setTab] = useState<"summary" | "analysis" | "climatology">("climatology");
  const [localProduct, setLocalProduct] = useState<"vegetation" | "water">("vegetation");
  const selectedProduct = onProductChange ? activeProduct : localProduct;
  const selectProduct = (product: "vegetation" | "water") => {
    setLocalProduct(product);
    onProductChange?.(product);
  };
  const activeAnalysis = selectedProduct === "water" ? waterAnalysis : a;
  const r = activeAnalysis?.result;
  const readyProducts = [
    a?.status === "completed" && a.result ? "Vegetation" : null,
    waterAnalysis?.status === "completed" && waterAnalysis.result ? "Surface Water" : null,
  ].filter(Boolean);
  const processingProducts = [
    ["Vegetation", a],
    ["Surface Water", waterAnalysis],
  ].filter(([, analysis]) => analysis?.status === "queued" || analysis?.status === "running")
    .map(([name]) => name);
  const withData = r?.monthly?.filter((m: any) => m.vegetation_km2 != null) ?? []; const avg = withData.length ? withData.reduce((s: number, m: any) => s + m.vegetation_km2, 0) / withData.length : null;
  const annualVegetation = [...new Set<number>(withData.map((m: any) => Number(m.month.slice(0, 4))))]
    .sort((x, y) => x - y)
    .map(year => {
      const months = withData.filter((m: any) => Number(m.month.slice(0, 4)) === year);
      return { year, mean: months.reduce((sum: number, m: any) => sum + m.vegetation_km2, 0) / months.length };
    });
  const firstAnnualVegetation = annualVegetation[0];
  const latestCompleteAnnualVegetation = annualVegetation.find(row => row.year === new Date().getFullYear() - 1);
  const annualVegetationChange = firstAnnualVegetation && latestCompleteAnnualVegetation && firstAnnualVegetation.year !== latestCompleteAnnualVegetation.year
    ? latestCompleteAnnualVegetation.mean - firstAnnualVegetation.mean
    : null;
  const annualVegetationChangePct = annualVegetationChange != null && firstAnnualVegetation.mean !== 0
    ? annualVegetationChange / firstAnnualVegetation.mean * 100
    : null;
  const seasonalAverages = [...(r?.seasonal ?? []).reduce((averages: Map<string, { total: number; count: number }>, s: any) => {
    if (s.vegetation_km2 != null) {
      const average = averages.get(s.season) ?? { total: 0, count: 0 };
      average.total += s.vegetation_km2;
      average.count += 1;
      averages.set(s.season, average);
    }
    return averages;
  }, new Map<string, { total: number; count: number }>()).entries()]
    .map(([season, values]) => ({ season, mean: values.total / values.count }));
  const maxAverageSeason = seasonalAverages.reduce<(typeof seasonalAverages)[number] | null>(
    (max, current) => !max || current.mean > max.mean ? current : max, null);
  const seasonal = (r?.seasonal ?? []).map((s: any) => ({ ...s, label: `${s.year} ${s.season}`, chart_vegetation_km2: s.vegetation_km2 ?? 0 }));
  const monthly = (r?.monthly ?? []).map((m: any) => ({ ...m, chart_vegetation_km2: m.vegetation_km2 ?? 0 }));
  return (<section className="results" aria-label="Results">
    <div className="res-head">
      <h3>{tab === "analysis" ? `${selectedProduct === "water" ? "Surface Water" : "Vegetation"}${aoiName ? ` · ${aoiName}` : ""}` : tab === "summary" ? "Summary" : "Climatology"}</h3>
      <span className="sp" style={{ flex: 1 }} />
      <div className="results-tabs" role="tablist" aria-label="Analysis panel sections">
        <button role="tab" aria-selected={tab === "summary"} className={tab === "summary" ? "selected" : ""} onClick={() => setTab("summary")}>Summary</button>
        <button role="tab" aria-selected={tab === "climatology"} className={tab === "climatology" ? "selected" : ""} onClick={() => setTab("climatology")}>Climatology</button>
        <button role="tab" aria-selected={tab === "analysis" && selectedProduct === "vegetation"} className={tab === "analysis" && selectedProduct === "vegetation" ? "selected" : ""} disabled={!a?.result} onClick={() => { selectProduct("vegetation"); setTab("analysis"); }}>Vegetation</button>
        <button role="tab" aria-selected={tab === "analysis" && selectedProduct === "water"} className={`water-tab${tab === "analysis" && selectedProduct === "water" ? " selected" : ""}`} disabled={!waterAnalysis?.result} onClick={() => { selectProduct("water"); setTab("analysis"); }}>Surface Water</button>
      </div>
    </div>
    {!!processingProducts.length && <div className="combined-analysis-status" role="status">
      {readyProducts.length
        ? `${readyProducts.join(" and ")} results are ready. ${processingProducts.join(" and ")} ${processingProducts.length === 1 ? "is" : "are"} still processing.`
        : `${processingProducts.join(" and ")} ${processingProducts.length === 1 ? "is" : "are"} processing.`}
    </div>}
    {tab === "summary" ? <div className="summary-report"><h4>Summary report</h4><p>A summary report for the selected area and time period will be shown here [Work in Progress].</p></div>
      : tab === "climatology" ? <ClimatologyPanel geometry={geometry} startYear={startYear} endYear={endYear} /> : selectedProduct === "water" ? r ? <WaterResults result={r} /> : null : r ? <>
    <div className="kpis">
      <div className="kpi"><b>{fmtKm2(r.aoi.area_km2)} km²</b><span>Area analysed{r.aoi.clipped_to_region ? " (clipped to region)" : ""}</span></div>
      <div className="kpi"><b>{avg == null ? "–" : fmtKm2(avg)} km²</b><span>Mean vegetation area (months with data)</span></div>
      <div className="kpi"><b>{annualVegetationChange == null ? "–" : `${annualVegetationChange > 0 ? "+" : ""}${fmtKm2(annualVegetationChange)} km²${annualVegetationChangePct == null ? "" : ` · ${annualVegetationChangePct > 0 ? "+" : ""}${annualVegetationChangePct.toFixed(1)}%`}`}</b><span>{firstAnnualVegetation && latestCompleteAnnualVegetation ? `${latestCompleteAnnualVegetation.year} vs base year ${firstAnnualVegetation.year} (${fmtKm2(firstAnnualVegetation.mean)} km²)` : "Annual change in average area under vegetation; requires a base year and the latest complete year"}</span></div>
      <div className="kpi"><b>{maxAverageSeason == null ? "–" : `${fmtKm2(maxAverageSeason.mean)} km² · ${maxAverageSeason.season}`}</b><span>Season with maximum average vegetation area</span></div>
    </div>
    <div className="chartbox"><h4>Seasonal | Area under Vegetation (km²)</h4>
      <div style={{ height: 220 }}><ResponsiveContainer><BarChart data={seasonal}>{grid}<XAxis dataKey="label" tick={tick} minTickGap={18} /><YAxis tick={tick} width={42} /><Tooltip content={<SeasonalVegetationTooltip />} />
        <Bar dataKey="chart_vegetation_km2" name="Vegetation km²" shape={<MissingDataBarShape />}>{seasonal.map((s: any, i: number) => <Cell key={i} fill={SEASON_COL[s.season]} />)}</Bar></BarChart></ResponsiveContainer></div>
      <div className="muted" style={{ fontSize: 11 }}>Seasonal Definitions: Winter (WN: Jan–Feb), Summer (SM: Mar–May), Monsoon (MO: Jun–Sep), and Post-Monsoon (PM: Oct–Dec)</div></div>
    <div className="chartbox"><h4>Annual | vegetation Intensity Area (km²)</h4>
      <div style={{ height: 260 }}><ResponsiveContainer><BarChart data={r.annual} reverseStackOrder={false}>{grid}<XAxis dataKey="year" tick={tick} /><YAxis tick={tick} width={42} /><Tooltip content={<AnnualTooltip />} />
        {ANNUAL_CATEGORIES.map(category => <Bar key={category.key} dataKey={category.key} name={category.label} fill={category.color} stackId="seasons" />)}
      </BarChart></ResponsiveContainer></div>
      <div className="annual-legend" aria-label="Annual category order" style ={{ display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap", fontSize: 11, marginBottom: 4}}>
        {ANNUAL_CATEGORIES.map(category => <span key={category.key}><i style={{ background: category.color }} />{category.label}</span>)}
      </div>
      <div className="muted" style={{ fontSize: 11 }}>Bars show the full analysed area in km².</div></div>
    <div className="chartbox"><h4>Monthly | Area under Vegetation (km²)</h4>
      <div style={{ height: 200 }}><ResponsiveContainer><BarChart data={monthly}>{grid}<XAxis dataKey="month" tick={{ fontSize: 10, fill: "#69756f" }} minTickGap={18} /><YAxis tick={tick} width={42} />
        <Tooltip content={<MonthlyVegetationTooltip />} />
        <Bar dataKey="chart_vegetation_km2" name="Vegetation km²" shape={<MissingDataBarShape />}>{monthly.map((m: any) => <Cell key={m.month} fill={monthlyCoverageStatus(m.observed_pct).color} />)}</Bar>
      </BarChart></ResponsiveContainer></div>
      <div className="muted" style={{ fontSize: 11,textAlign: "center" }}>{Object.values(MONTHLY_COVERAGE).map(s => <span key={s.label} style={{ marginRight: 10, whiteSpace: "nowrap" }}><span aria-hidden="true" style={{ display: "inline-block", width: 9, height: 9, borderRadius: "50%", background: s.color, marginRight: 4 }} />{s.label}</span>)}</div>
      </div>
    <div className="climate-method vegetation-method"><b>Source</b><p><a href="https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S2_SR_HARMONIZED" target="_blank" rel="noreferrer">Sentinel-2 Level-2A</a> surface-reflectance imagery (red/B4 and near-infrared/B8 bands), accessed through Google Earth Engine. Monthly NDVI is cloud-masked using the Sentinel-2 Scene Classification Layer and classified using the configured vegetation thresholds. This is a rule-based vegetation indicator, not a validated land-cover map.</p></div>
    <div className="foot"style={{ fontSize: 11, marginTop: 10 }}>All settings are in <code>metadata.json</code> inside the ZIP.</div>
    </> : <div className="climate-placeholder"><h4>Analysis results</h4><p>Run the vegetation analysis to view its charts. Climatology can be used independently.</p></div>}
  </section>);
}
