export const fmtKm2 = (v: number | null | undefined) => v == null ? "–" : v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);

export interface Chip { tone: "ok" | "warn" | "err" | "busy"; text: string; detail?: string }
/** One honest status line for the header, derived only from the backend's store status. */
export function storeChip(s: any): Chip {
  if (!s) return { tone: "warn", text: "Connecting…" };
  if (s.active_run) {
    const what = s.active_run.kind === "export" ? "Preparing export" : "Processing vegetation data";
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
