function significantDecimalPlaces(value: number) {
  const exponent = Number(Number(value.toPrecision(1)).toExponential().split("e")[1]);
  return Math.max(0, -exponent);
}

export function formatMeasurement(value: number, digits = 2) {
  if (!Number.isFinite(value)) return "—";
  if (value !== 0 && Math.abs(value) < 0.01) {
    const [mantissa, exponent] = Math.abs(value).toExponential().split("e");
    const rounded = Math.sign(value) * Number(`${Math.round(Number(mantissa))}e${exponent}`);
    const places = significantDecimalPlaces(rounded);
    return places > 100 ? rounded.toExponential(0) : rounded.toFixed(places);
  }
  return value.toFixed(digits);
}

export const fmtKm2 = (v: number | null | undefined) => v == null ? "–" : formatMeasurement(v, v >= 100 ? 0 : v >= 10 ? 1 : 2);

export function chartDecimalPlaces(values: number[]) {
  const finite = [...new Set(values.filter(Number.isFinite))];
  const minimum = Math.min(100, Math.max(2, ...finite.filter(value => value !== 0 && Math.abs(value) < 0.01)
    .map(value => significantDecimalPlaces(value) + 1)));
  for (let digits = minimum; digits <= 100; digits++) {
    const labels = finite.map(value => value.toFixed(digits));
    if (new Set(labels).size === finite.length &&
        finite.every((value, index) => value === 0 || Number(labels[index]) !== 0)) return digits;
  }
  return 100;
}

export function chartNumber(value: number, digits?: number) {
  if (digits === undefined) return formatMeasurement(value);
  if (!Number.isFinite(value)) return "—";
  const formatted = value.toFixed(digits);
  return value !== 0 && digits === 100 && Math.abs(value) < 1e-99 ? String(value) : formatted;
}

export function intensityAxisProps(area: unknown) {
  if (typeof area !== "number" || !Number.isFinite(area) || area <= 0) return {};
  const ticks = [0, area / 4, area / 2, area * 3 / 4, area];
  const digits = chartDecimalPlaces(ticks);
  return {
    domain: [0, area] as [number, number],
    ticks,
    tickFormatter: (value: number) => chartNumber(value, digits),
  };
}

export function chartTickNumber(value: number, digits?: number) {
  return Number.isFinite(value) && value !== 0 && Math.abs(value) < 0.01 ? String(value) : chartNumber(value, digits);
}

/** Narrow no-break space placed between a value and its unit. */
export const UNIT_SPACE = "\u202f";

/**
 * Single report formatting helper (PDR P12): fixed precision, grouped
 * thousands, and no "-0" artefacts from rounded negative values.
 */
export function reportNumber(value: number, digits = 2): string {
  if (!Number.isFinite(value)) return "—";
  const formatted = new Intl.NumberFormat("en", { maximumFractionDigits: digits }).format(value);
  return formatted.replace(/^-(?=0(\.0+)?$)/, "");
}

/** Formats a value with its unit, keeping the unit on the same line. */
export function reportMeasure(value: number, unit: string, digits = 2): string {
  return `${reportNumber(value, digits)}${UNIT_SPACE}${unit}`;
}

const axisLabelStyle = { fontSize: 11, fill: "#506057" };
export const chartXAxisLabel = (value: string) => ({ value, position: "insideBottom" as const, style: axisLabelStyle });
export const chartYAxisLabel = (value: string) => ({ value, angle: -90, position: "insideLeft" as const,
  offset: 12, textAnchor: "middle" as const, style: axisLabelStyle });

export interface Chip { tone: "ok" | "warn" | "err" | "busy"; text: string; detail?: string }
/** One honest status line for the header, derived only from the backend's store status. */
export function storeChip(s: any): Chip {
  if (!s) return { tone: "warn", text: "Connecting…" };
  if (s.active_run) {
    const what = s.active_run.kind === "export" ? "Preparing export"
      : s.active_run.kind === "runoff" ? "Processing terrain data"
        : s.active_run.kind === "batch" ? "Processing analysis"
          : s.active_run.product === "terrain" ? "Processing terrain data"
          : s.active_run.product === "water" ? "Processing surface water data"
            : s.active_run.product === "area_profile" ? "Processing Site Profile" : "Processing vegetation data";
    return { tone: "busy", text: what };
  }
  if (!s.ready) return { tone: "err", text: "Vegetation store unavailable", detail: s.problem };
  const failed = (s.failed_months?.length ?? 0) > 0;
  const cells = s.cached_cells ?? 0, products = s.cached_cell_months ?? 0;
  return {
    tone: failed ? "warn" : "ok",
    text: cells ? `${cells.toLocaleString()} cached cells` : "Ready · data loads on demand",
    detail: `${products.toLocaleString()} cell-month products${s.latest_month ? ` · latest ${s.latest_month}` : ""}${failed ? ` · ${s.failed_months.length} failed` : ""}`,
  };
}
