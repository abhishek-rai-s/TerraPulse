import { useEffect, useRef, useState } from "react";
import { get, ApiError } from "../api";

type Dataset = { id: string; name: string; latest_data: string | null };
export type MapViewSummary = { widthKm: number; heightKm: number; lat: number; lon: number };

const dateFormat = new Intl.DateTimeFormat("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

function coordinate(value: number, positive: string, negative: string) {
  return `${Math.abs(value).toFixed(4)}° ${value >= 0 ? positive : negative}`;
}

export default function WorkspaceStatusBar({ lastUpdated, view, downloadSummary, coverageVisible = false, coverageAggregated = false, onCoverageVisibleChange, coverageMessage = "" }: { lastUpdated?: string | null; view: MapViewSummary | null; downloadSummary?: string; coverageVisible?: boolean; coverageAggregated?: boolean; onCoverageVisibleChange?: (visible: boolean) => void; coverageMessage?: string }) {
  const [datasets, setDatasets] = useState<Dataset[] | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const control = useRef<HTMLDivElement>(null);

  useEffect(() => {
    get<{ datasets: Dataset[] }>("/api/datasets")
      .then(response => setDatasets(response.datasets))
      .catch((reason: unknown) => setError(reason instanceof ApiError ? reason.message : "Could not load dataset metadata."));
  }, []);

  useEffect(() => {
    if (!open) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!control.current?.contains(event.target as Node)) setOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [open]);

  return <footer className="workspace-statusbar" aria-label="Workspace status">
    <div className="statusbar-left">
      <div className="statusbar-updated" title={downloadSummary}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="5" width="17" height="16" rx="2" /><path d="M7.5 3v4M16.5 3v4M4 9h16" /></svg>
        <span>Last updated: {lastUpdated ? dateFormat.format(new Date(lastUpdated)) : "Unknown"}</span>
      </div>
      <div className="coverage-status-control">
        <label className="coverage-switch-label" title="Show cached coverage in the current map view">
          <input type="checkbox" role="switch" checked={coverageVisible} onChange={event => onCoverageVisibleChange?.(event.target.checked)} />
          <span className="coverage-switch-track" aria-hidden="true"><i /></span>
          <span>Data coverage</span>
        </label>
        {coverageVisible && <div className="coverage-legend" aria-label={coverageAggregated ? "Coverage share legend" : "Coverage years legend"}>
          {coverageAggregated ? <>
          <span><i className="coverage-swatch coverage-share-1" />1–4%</span>
          <span><i className="coverage-swatch coverage-share-5" />5–19%</span>
          <span><i className="coverage-swatch coverage-share-20" />20–49%</span>
          <span><i className="coverage-swatch coverage-share-50" />50–79%</span>
          <span><i className="coverage-swatch coverage-share-80" />80%+</span>
          </> : <>
          <span><i className="coverage-swatch coverage-1" />1 year</span>
          <span><i className="coverage-swatch coverage-2" />2–3</span>
          <span><i className="coverage-swatch coverage-4" />4–6</span>
          <span><i className="coverage-swatch coverage-7" />7+</span>
          </>}
        </div>}
        {coverageVisible && coverageMessage && <span className="coverage-message" role="status">{coverageMessage}</span>}
      </div>
    </div>
    <div className="dataset-status-control" ref={control}>
      <button className="dataset-status-button" type="button" aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(value => !value)}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 3 9 4.5-9 4.5-9-4.5L12 3Z" /><path d="m3 12 9 4.5 9-4.5M3 16.5 12 21l9-4.5" /></svg>
        Datasets{datasets ? ` (${datasets.length})` : ""}
      </button>
      {open && <section className="dataset-popover" role="dialog" aria-label="Datasets and latest data">
        <div className="dataset-popover-heading">
          <h3>Datasets</h3>
          <button className="dataset-close" type="button" aria-label="Close datasets" onClick={() => setOpen(false)}>×</button>
        </div>
        {error ? <p className="dataset-error" role="alert">{error}</p> : datasets === null ? <p className="dataset-message" role="status">Loading dataset metadata…</p> :
          <div className="dataset-table-scroll"><table><thead><tr><th>Dataset</th><th>Latest data</th></tr></thead>
            <tbody>{datasets.map(dataset => <tr key={dataset.id}><td>{dataset.name}</td><td>{dataset.latest_data ? dateFormat.format(new Date(`${dataset.latest_data}T00:00:00Z`)) : "Unknown"}</td></tr>)}
            {datasets.length === 0 && <tr><td colSpan={2}>No datasets configured</td></tr>}</tbody>
          </table></div>}
      </section>}
    </div>
    <div className="statusbar-view" aria-label="Current map view">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21s7-6.2 7-12a7 7 0 1 0-14 0c0 5.8 7 12 7 12Z" /><circle cx="12" cy="9" r="2.5" /></svg>
      {view ? <span>Current view: {view.widthKm.toFixed(0)} × {view.heightKm.toFixed(0)} km <i /> {coordinate(view.lat, "N", "S")}, {coordinate(view.lon, "E", "W")}</span> : <span>Current view: Loading…</span>}
    </div>
  </footer>;
}
