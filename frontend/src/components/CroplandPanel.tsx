import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, XAxis, YAxis } from "recharts";
import { get } from "../api";
import { axisTickNumber, chartXAxisLabel, chartYAxisLabel, chartNumber, fmtKm2, formatMeasurement, intensityAxisProps } from "../lib/format";
import { DATASETS } from "../lib/references";
import { AGRI_CROP_COMBINATIONS, VEGETATION_INTENSITY, seasonMonthRange } from "../lib/report-palette";
import Tooltip from "./ChartTooltip";
import ExpandableChart from "./ExpandableChart";

/* Dashboard Vegetation > Cropland: crop results saved by the analysis run (GET /api/analyses/{id}/crop). */

type Row = Record<string, any>;
type CropSummary = Record<string, any> & { has_cropland?: boolean; seasons?: Record<string, number[]> };
export type CropResults = { calendar: { annual: Row[]; summary: CropSummary }; agricultural: { annual: Row[]; summary: CropSummary } };

const tick = { fontSize: 11, fill: "#69756f" };
const grid = <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} />;
const SEASONS = [["kharif", "Kharif"], ["rabi", "Rabi"], ["zaid", "Zaid"]] as const;
const signed = (value: number) => `${value > 0 ? "+" : value < 0 ? "−" : ""}${fmtKm2(Math.abs(value))} km²`;
const pct = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? ` · ${formatMeasurement(value, 0)}%` : "";

function CropTooltip({ active, label, payload = [], categories }: {
  active?: boolean; label?: string | number; categories: ReadonlyArray<{ key: string; label: string; color: string }>;
  payload?: Array<{ dataKey?: string | number; value?: number | null; payload?: Row }>;
}) {
  if (!active || !payload.length) return null;
  const row = payload[0]?.payload ?? {};
  return (
    <div style={{ padding: "8px 10px", background: "#fff", border: "1px solid #cfd8d2", borderRadius: 6 }}>
      <div style={{ marginBottom: 4, fontWeight: 600 }}>{label}{row.mask_fallback ? ` (${row.mask_year} land-cover mask)` : ""}</div>
      {row.cropland_km2 == null
        ? <div>{row.status_reason ?? "No data"}</div>
        : <>
          {categories.map(category => {
            const value = row[category.key];
            return <div key={category.key}><i style={{ display: "inline-block", width: 8, height: 8, marginRight: 6, background: category.color }} />{category.label}: {value == null ? "no data" : `${chartNumber(Number(value))} km²`}</div>;
          })}
          <div style={{ marginTop: 4 }}>Cropland: {chartNumber(Number(row.cropland_km2))} km²</div>
        </>}
    </div>
  );
}

function Legend({ items, columns }: { items: ReadonlyArray<{ key: string; label: string; color: string }>; columns?: number }) {
  return <div className="annual-legend" style={columns
    ? { display: "grid", gridTemplateColumns: `repeat(${columns}, max-content)`, justifyContent: "center", gap: "4px 14px", fontSize: 11, marginBottom: 4 }
    : { display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap", fontSize: 11, marginBottom: 4 }}>
    {items.map(item => <span key={item.key}><i style={{ background: item.color }} />{item.label}</span>)}
  </div>;
}
const AGRI_LEGEND = AGRI_CROP_COMBINATIONS.filter(item => item.key !== "no_data_km2");
const NO_DATA = AGRI_CROP_COMBINATIONS.filter(item => item.key === "no_data_km2");

function StackedCropChart({ rows, xKey, xLabel, categories, maxArea, height }: {
  rows: Row[]; xKey: string; xLabel: string; categories: ReadonlyArray<{ key: string; label: string; color: string }>;
  maxArea: number | undefined; height: number;
}) {
  return <div className="chart-expandable-plot" style={{ height }}><ResponsiveContainer><BarChart data={rows}>{grid}
    <XAxis dataKey={xKey} tick={tick} height={45} label={chartXAxisLabel(xLabel)} />
    <YAxis tick={tick} width={85} tickFormatter={value => axisTickNumber(Number(value))} label={chartYAxisLabel("Cropland area (km²)")} {...intensityAxisProps(maxArea)} />
    <Tooltip content={<CropTooltip categories={categories} />} />
    {categories.map(category => <Bar isAnimationActive={false} key={category.key} dataKey={category.key} name={category.label} fill={category.color} stackId="crop" />)}
  </BarChart></ResponsiveContainer></div>;
}

export function CropCards({ crops }: { crops: CropResults }) {
  const agri = crops.agricultural.summary;
  const change = agri.change;
  const changePct = change && change.start_cropland_km2 ? 100 * change.cropland_km2 / change.start_cropland_km2 : null;
  const year = agri.map_label ? `agricultural year ${agri.map_label}` : "latest agricultural year";
  return <div className="cropland-cards">
    <div className="kpis cropland-kpis-2">
      <div className="kpi"><b>{agri.cropland_km2 == null ? "–" : `${fmtKm2(agri.cropland_km2)} km²`}</b>
        <span>Cropland area, {year}{agri.map_mask_fallback ? ` (${agri.map_mask_year} land-cover map)` : ""}</span></div>
      <div className="kpi"><b>{change ? `${signed(change.cropland_km2)}${changePct == null ? "" : ` · ${changePct > 0 ? "+" : ""}${formatMeasurement(changePct, 1)}%`}` : "–"}</b>
        <span>{change
          ? `Cropland change, ${change.start_label} to ${change.end_label}; cropped in 2+ seasons ${signed(change.multi_season_km2)}`
          : "Cropland change; needs two agricultural years with their own land-cover map"}</span></div>
    </div>
    <div className="kpis cropland-kpis-3">
      {SEASONS.map(([key, label]) => <div className="kpi" key={key}>
        <b>{agri[`${key}_km2`] == null ? "–" : `${fmtKm2(agri[`${key}_km2`])} km²${pct(agri[`${key}_pct`])}`}</b>
        <span>{label} ({seasonMonthRange(agri.seasons?.[key])}) cropped area, {year}</span>
      </div>)}
    </div>
  </div>;
}

export default function CroplandPanel({ vegetationId, areaProfileId }: { vegetationId?: string; areaProfileId?: string }) {
  const [crops, setCrops] = useState<CropResults | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setCrops(null); setError(null);
    if (!vegetationId || !areaProfileId) return;
    let live = true;
    setBusy(true);
    get<CropResults>(`/api/analyses/${vegetationId}/crop?area_profile_id=${encodeURIComponent(areaProfileId)}`)
      .then(value => { if (live) setCrops(value); })
      .catch((reason: unknown) => { if (live) setError(reason instanceof Error ? reason.message : String(reason)); })
      .finally(() => { if (live) setBusy(false); });
    return () => { live = false; };
  }, [vegetationId, areaProfileId]);

  if (!vegetationId || !areaProfileId) {
    return <div className="climate-placeholder"><h4>Cropland</h4><p>Run vegetation together with Site Profile (land cover) to see cropping intensity on cropland.</p></div>;
  }
  if (busy) return <p className="muted climate-note" role="status">Loading cropland results…</p>;
  if (error) return <p className="err climate-note" role="alert">{error}</p>;
  if (!crops) return null;
  if (!crops.agricultural.summary.has_cropland && !crops.calendar.summary.has_cropland) {
    return <div className="climate-placeholder"><h4>Cropland</h4><p>No cells are mapped as Crops in the land cover, so there is no cropland to analyse.</p></div>;
  }
  const agriRows = crops.agricultural.annual;
  const calendarRows = crops.calendar.annual;
  // one y-axis for both charts: the largest cropland bar of either
  const maxCropland = Math.max(0, ...[...agriRows, ...calendarRows].map(row => Number(row.cropland_km2) || 0)) || undefined;
  const seasons = crops.agricultural.summary.seasons;
  const seasonText = SEASONS.map(([key, label]) => `${label} (${seasonMonthRange(seasons?.[key])})`).join(", ");
  return <div className="cropland-results">
    <CropCards crops={crops} />
    <ExpandableChart className="chartbox" title="Agricultural year | Crop season combinations (km²)"><h4>Agricultural year | Crop season combinations (km²)</h4>
      {agriRows.length
        ? <StackedCropChart rows={agriRows} xKey="label" xLabel="Agricultural year (June–May)" categories={AGRI_CROP_COMBINATIONS} maxArea={maxCropland} height={280} />
        : <p className="muted">No complete agricultural year (June to May) falls inside the analysis period.</p>}
      <Legend items={AGRI_LEGEND} columns={4} />
      <Legend items={NO_DATA} />
      <div className="muted" style={{ fontSize: 11 }}>Cropland in each combination of crop seasons it was green in: {seasonText}. Bar height is cropland area.</div>
    </ExpandableChart>
    <ExpandableChart className="chartbox" title="Annual | Crop intensity by vegetated seasons (km²)"><h4>Annual | Crop intensity by vegetated seasons (km²)</h4>
      <StackedCropChart rows={calendarRows} xKey="year" xLabel="Year" categories={VEGETATION_INTENSITY} maxArea={maxCropland} height={260} />
      <Legend items={VEGETATION_INTENSITY} />
      <div className="muted" style={{ fontSize: 11 }}>Calendar seasons: Winter (Jan–Feb), Summer (Mar–May), Monsoon (Jun–Sep), Post-monsoon (Oct–Dec). Same y-axis as the chart above.</div>
    </ExpandableChart>
    <div className="climate-method vegetation-method"><b>Agricultural year</b><p>
      An agricultural year runs from June to May and is named after both calendar years it covers: 2023-24 is June 2023 to May 2024, so its Rabi season (Nov–Feb) spans the turn of the year.
      <br /><br />
      Each season is classified with the vegetation rule on its combined monthly NDVI; a season with no clear-sky observation counts as not cropped. Cropland is the Crops class of the <a href={DATASETS.esri_lulc.url} target="_blank" rel="noreferrer">{DATASETS.esri_lulc.name}</a> map of the year the agricultural year starts in (the latest earlier map when that year has none). NDVI seasons are not confirmed crop cycles.
    </p></div>
  </div>;
}
