import { useMemo, useState } from "react";
import {
  CROP_SEASONS, DEFAULT_AGRI_SEASONS, STAGE_DASH, STAGE_LABEL, WATER_CYCLE_COLORS, YEAR_EDGE, analysisLane, contiguousRuns, layoutPeakLabels,
  peakMonth, rgb, rollingThreeMonth, scaleToUnit, smoothBand, smoothPath,
} from "../lib/water-cycle-seasons";
import type { MonthSeries } from "../lib/water-cycle-seasons";

type Row = Record<string, unknown>;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const SOIL_LAYERS = ["sm0", "sm1", "sm2"] as const;

type Indicator = {
  key: string; name: string; legend?: string; unit: string; short: string; color: string; digits: number;
  dash?: string; cap?: "butt" | "round"; band?: boolean;
};
const WATER_CYCLE_INDICATORS: Indicator[] = [
  { key: "rain", name: "Rainfall", unit: "mm", short: "Rain", color: rgb(WATER_CYCLE_COLORS.rain), digits: 0 },
  { key: "sm_root", name: "Soil moisture", unit: "m³/m³", short: "Soil", color: rgb(WATER_CYCLE_COLORS.soil), digits: 2, band: true },
  { key: "green_km2", name: "Green cover", legend: "Green cover, all vegetation", unit: "km²", short: "Green", color: rgb(WATER_CYCLE_COLORS.green), digits: 2, dash: "10 5" },
  { key: "crop_green_km2", name: "Green cover on cropland", legend: "Green cover, crops only", unit: "km²", short: "Crops", color: rgb(WATER_CYCLE_COLORS.crop), digits: 2, dash: "4 3" },
  { key: "water_km2", name: "Surface water", unit: "km²", short: "Water", color: rgb(WATER_CYCLE_COLORS.water), digits: 2, dash: "0.5 5", cap: "round" },
  { key: "well_level_m", name: "Well level vs mean", unit: "m", short: "Wells", color: rgb(WATER_CYCLE_COLORS.well), digits: 1, dash: "7 6 0.5 6", cap: "round" },
];

const value = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const column = (months: Row[], key: string): MonthSeries => MONTHS.map((_, i) => value(months[i]?.[key]));

export type ProcessedCycle = {
  series: Array<Indicator & { smoothed: MonthSeries; scaled: MonthSeries; peak: number | null }>;
  band: Array<{ lo: number; hi: number } | null> | null;
};

/** 3-month rolling mean then 0–1 scaling for every indicator; soil band = range of the three scaled layers. */
export function processWaterCycle(months: Row[]): ProcessedCycle {
  const series = WATER_CYCLE_INDICATORS.flatMap(ind => {
    const smoothed = rollingThreeMonth(column(months, ind.key));
    const scaled = scaleToUnit(smoothed);
    return scaled ? [{ ...ind, smoothed, scaled, peak: peakMonth(smoothed) }] : [];
  });
  const layers = SOIL_LAYERS.map(key => scaleToUnit(rollingThreeMonth(column(months, key)))).filter((s): s is MonthSeries => !!s);
  const band = layers.length >= 2 ? MONTHS.map((_, i) => {
    const vals = layers.map(l => l[i]).filter((v): v is number => v != null);
    return vals.length >= 2 ? { lo: Math.min(...vals), hi: Math.max(...vals) } : null;
  }) : null;
  return { series, band };
}

/* ---- layout (viewBox units ≈ CSS px at the report's content width) ---- */
const W = 960, LEFT = 74, RIGHT = W - 34;
const COL = (RIGHT - LEFT) / 12;
const PLOT_TOP = 44, PLOT_H = 250, PLOT_BOTTOM = PLOT_TOP + PLOT_H;
const Y_MIN = -0.12, Y_MAX = 1.12;
const LANE_FIRST = PLOT_BOTTOM + 52, LANE_STEP = 36;
const H = LANE_FIRST + LANE_STEP * (CROP_SEASONS.length - 1) + 18;
const MUTED = "#5f6b73", GRID = "#e6eae8", PEAK = "#8a959c";
const ARROW = 9, TICK = 7;

/** Season start: a vertical bar. */
function StartMark({ at, laneY, color }: { at: number; laneY: number; color: string }) {
  return <line x1={at} x2={at} y1={laneY - TICK} y2={laneY + TICK} stroke={color} strokeWidth={2.5} strokeLinecap="butt" />;
}
/** Season end: an arrowhead against a vertical bar. */
function EndMark({ at, laneY, color }: { at: number; laneY: number; color: string }) {
  return <g>
    <polygon points={`${at - 1.5},${laneY} ${at - 1.5 - ARROW},${laneY - 5} ${at - 1.5 - ARROW},${laneY + 5}`} fill={color} />
    <line x1={at} x2={at} y1={laneY - TICK} y2={laneY + TICK} stroke={color} strokeWidth={2.5} strokeLinecap="butt" />
  </g>;
}

const x = (u: number) => LEFT + (u + 0.5) * COL;
const y = (v: number) => PLOT_TOP + ((Y_MAX - v) / (Y_MAX - Y_MIN)) * PLOT_H;

function fmtValue(v: number, digits: number) {
  return v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** `seasons`: the analysis crop seasons (months 1-12), drawn bold; the national timelines outside them are thin. */
export function WaterCycleSeasonsChart({ months, seasons = DEFAULT_AGRI_SEASONS }: { months: Row[]; seasons?: Record<string, number[]> }) {
  const { series, band } = useMemo(() => processWaterCycle(months), [months]);
  const [hover, setHover] = useState<number | null>(null);
  if (series.length < 2) return null;

  const peaks = new Map<number, string[]>();
  for (const s of series) if (s.peak != null) peaks.set(s.peak, [...(peaks.get(s.peak) ?? []), s.short]);
  const peakLabels = layoutPeakLabels([...peaks].map(([month, names]) => ({ month, text: `${names.join(" · ")} peak` })), x, [4, W - 4]);

  const bandPath = band ? contiguousRuns(band.map(b => b?.hi ?? null)).map(run =>
    run.length > 1 ? smoothBand(run.map(i => [x(i), y(band[i]!.hi)]), run.map(i => [x(i), y(band[i]!.lo)])) : "").join("") : "";

  const columnTitle = (i: number) => `${MONTHS[i]} (3-month average): ` + series.map(s => {
    const v = s.smoothed[i];
    const text = v == null ? "not enough data" : `${s.key === "well_level_m" && v > 0 ? "+" : ""}${fmtValue(v, s.digits)} ${s.unit}`;
    return `${s.name}${s.key === "sm_root" ? " 0–100 cm" : ""} ${text}`;
  }).join("; ");

  return (
    <div className="report-wcs">
      <svg className="report-wcs-svg" viewBox={`0 0 ${W} ${H}`} role="img"
        aria-label="Line chart of rainfall, soil moisture, green cover (all vegetation and crops only), surface water and well level by calendar month, each scaled from its own low to high, with Kharif, Rabi and Zaid crop-season timelines below">
        {/* gridlines and y labels */}
        {[0, 1].map(v => (
          <g key={v}>
            <line x1={LEFT} x2={RIGHT} y1={y(v)} y2={y(v)} stroke={GRID} strokeWidth={1} />
            <text x={LEFT - 10} y={y(v) + 4} textAnchor="end" className="report-wcs-axis">{v ? "High" : "Low"}</text>
          </g>
        ))}

        {/* peak markers */}
        {[...peaks.keys()].map(month => (
          <line key={month} x1={x(month)} x2={x(month)} y1={PLOT_TOP - 6} y2={PLOT_BOTTOM} stroke={PEAK} strokeWidth={1.5} strokeDasharray="6 4" />
        ))}
        {peakLabels.map(label => (
          <text key={label.month} x={x(label.month)} y={PLOT_TOP - 12 - label.row * 14} textAnchor={label.anchor} className="report-wcs-peak">{label.text}</text>
        ))}

        {/* soil band, then the lines */}
        {bandPath && <path d={bandPath} fill={rgb(WATER_CYCLE_COLORS.soil)} fillOpacity={0.14} stroke="none" />}
        {series.map(s => contiguousRuns(s.scaled).map(run => run.length > 1
          ? <path key={`${s.key}-${run[0]}`} d={smoothPath(run.map(i => [x(i), y(s.scaled[i]!)]))} fill="none" stroke={s.color}
              strokeWidth={2.5} strokeDasharray={s.dash} strokeLinecap={s.cap ?? "butt"} strokeLinejoin="round" />
          : <circle key={`${s.key}-${run[0]}`} cx={x(run[0])} cy={y(s.scaled[run[0]]!)} r={2} fill={s.color} />))}

        {/* hover dots */}
        {hover != null && series.map(s => s.scaled[hover] == null ? null :
          <circle key={s.key} cx={x(hover)} cy={y(s.scaled[hover]!)} r={4} fill={s.color} stroke="#fff" strokeWidth={1.5} pointerEvents="none" />)}

        {/* month axis */}
        {MONTHS.map((m, i) => <text key={m} x={x(i)} y={PLOT_BOTTOM + 20} textAnchor="middle" className="report-wcs-axis">{m}</text>)}

        {/* month boundaries across the lanes: each season fills whole month columns */}
        {MONTHS.map((m, i) => i === 0 ? null : <line key={`edge-${m}`} x1={x(i - 0.5)} x2={x(i - 0.5)} y1={PLOT_BOTTOM + 30} y2={H - 6}
          stroke={GRID} strokeWidth={1} />)}

        {/* crop-season lanes: bold = analysis season, thin = national timeline beyond it */}
        {CROP_SEASONS.map((season, k) => {
          const laneY = LANE_FIRST + k * LANE_STEP;
          const window = seasons[season.key];
          if (!window?.length) return null;
          const g = analysisLane(season, window);
          return (
            <g key={season.key}>
              <text x={4} y={laneY + 4} fill={season.color} className="report-wcs-lane">{season.label}</text>
              <line x1={LEFT} x2={RIGHT} y1={laneY} y2={laneY} stroke={GRID} strokeWidth={1} />
              {g.thin.map((piece, i) => <line key={`thin-${i}`} className="report-wcs-overlap" x1={x(piece.from)} x2={x(piece.to)} y1={laneY} y2={laneY}
                stroke={season.color} strokeOpacity={0.6} strokeWidth={2} />)}
              {g.bold.map((piece, i) => {
                const endsAtArrow = Math.abs(piece.to - g.end) < 1e-9 && piece.to !== YEAR_EDGE;
                const style = STAGE_DASH[piece.stage];
                return <line key={i} x1={x(piece.from)} x2={x(piece.to) - (endsAtArrow ? ARROW : 0)} y1={laneY} y2={laneY}
                  stroke={season.color} strokeWidth={3} strokeDasharray={style.dash} strokeLinecap={style.cap} />;
              })}
              {g.labels.map(label => (
                <text key={label.stage} x={x(label.at)} y={laneY - 9} textAnchor="middle" className="report-wcs-stage">{STAGE_LABEL[label.stage]}</text>
              ))}
              <StartMark at={x(g.start)} laneY={laneY} color={season.color} />
              <EndMark at={x(g.end)} laneY={laneY} color={season.color} />
              {g.wraps && <>
                <text x={RIGHT + 4} y={laneY + 5} fill={season.color} className="report-wcs-continue">»</text>
                <text x={LEFT - 4} y={laneY + 5} textAnchor="end" fill={season.color} className="report-wcs-continue">»</text>
              </>}
            </g>
          );
        })}

        {/* hover targets: one column per month over the plot */}
        {MONTHS.map((m, i) => (
          <rect key={m} x={x(i) - COL / 2} y={PLOT_TOP - 6} width={COL} height={PLOT_H + 30} fill="transparent"
            onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
            <title>{columnTitle(i)}</title>
          </rect>
        ))}
      </svg>

      <div className="report-chart-legend report-wcs-legend">
        {series.map(s => (
          <span key={s.key}>
            <svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true">
              {s.band && band && <rect x={0} y={1} width={30} height={10} fill={s.color} fillOpacity={0.14} />}
              <line x1={1} x2={29} y1={6} y2={6} stroke={s.color} strokeWidth={2.5} strokeDasharray={s.dash} strokeLinecap={s.cap ?? "butt"} />
            </svg>
            {s.legend ?? s.name} ({s.unit}{s.key === "sm_root" ? ", 0–100 cm; band = layer range" : ""})
          </span>
        ))}
        {!series.some(s => s.key === "sm_root") && band && (
          <span>
            <svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true"><rect x={0} y={1} width={30} height={10} fill={rgb(WATER_CYCLE_COLORS.soil)} fillOpacity={0.14} /></svg>
            Soil moisture (range of depth layers)
          </span>
        )}
      </div>
      <div className="report-chart-legend report-wcs-legend">
        <span><svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true"><line x1={4} x2={4} y1={0} y2={12} stroke={MUTED} strokeWidth={2.5} /><line x1={4} x2={28} y1={6} y2={6} stroke={MUTED} strokeWidth={3} /></svg>Season start</span>
        <span><svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true"><line x1={2} x2={17} y1={6} y2={6} stroke={MUTED} strokeWidth={3} /><polygon points="25,6 16,1 16,11" fill={MUTED} /><line x1={26.5} x2={26.5} y1={0} y2={12} stroke={MUTED} strokeWidth={2.5} /></svg>Season end</span>
        {(["sow", "harvest"] as const).map(stage => (
          <span key={stage}>
            <svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true">
              <line x1={2} x2={28} y1={6} y2={6} stroke={MUTED} strokeWidth={3} strokeDasharray={STAGE_DASH[stage].dash} strokeLinecap={STAGE_DASH[stage].cap} />
            </svg>
            {{ sow: "Sowing", harvest: "Harvest" }[stage]}
          </span>
        ))}
        <span><svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true">
          <line x1={1} x2={29} y1={6} y2={6} stroke={MUTED} strokeOpacity={0.6} strokeWidth={2} />
          </svg>National timeline beyond the Analysis Seasons (overlap)</span>
        <span><b className="report-wcs-continue-key">»</b>Continues</span>
        <span><svg className="report-wcs-sample" viewBox="0 0 30 12" aria-hidden="true"><line x1={1} x2={29} y1={6} y2={6} stroke={PEAK} strokeWidth={1.5} strokeDasharray="6 4" /></svg>Peak month</span>
      </div>
    </div>
  );
}
