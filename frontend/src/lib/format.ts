export function fmtEta(sec?: number | null): string {
  if (sec == null || !isFinite(sec) || sec <= 0) return "–";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? `${h} h ${m} min` : m ? `${m} min` : "<1 min";
}
export const fmtKm2 = (v: number | null | undefined) => v == null ? "–" : v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
export const fmtDate = (iso?: string | null) => iso ? new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "–";

export interface Chip { tone: "ok" | "warn" | "err" | "busy"; text: string; detail?: string }
/** One honest status line for the header, derived only from the backend's store status. */
export function storeChip(s: any): Chip {
  if (!s) return { tone: "warn", text: "Connecting…" };
  if (s.active_run) {
    const r = s.active_run; const what = r.kind === "bootstrap" ? "Downloading data" : "Updating data";
    return { tone: "busy", text: `${what}: ${r.current ?? "starting"} (${r.done ?? 0}/${r.total ?? "?"})`, detail: `ETA ${fmtEta(r.eta_seconds)}` };
  }
  if (!s.ready) return { tone: "err", text: "No data yet", detail: s.problem ?? "Run the bootstrap script" };
  const stale = !!(s.last_run && (s.last_run.status === "aborted" || s.last_run.status === "completed_with_failures")) || (s.failed_months?.length ?? 0) > 0;
  const pct = s.months_expected ? Math.round(100 * s.months_done / s.months_expected) : 0;
  return { tone: stale || pct < 100 ? "warn" : "ok", text: `Data to ${s.latest_month}`, detail: `updated ${fmtDate(s.last_processed_at)}${stale ? " · last run had problems" : ""}` };
}
