import { useEffect, useMemo, useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { groundwaterPreview, post } from "../api";
import ExpandableChart from "./ExpandableChart";

type Row = { month: string; groundwater_mbgl_idw: number | null; groundwater_elevation_idw: number | null; stations_used: number; selection_radius_km: number | null; confidence: string };
type Station = { station_id: string; station_code: string; station_name: string; agency: string; latitude: number; longitude: number; month: string; groundwater_mbgl: number; groundwater_elevation_m: number | null; dem_elevation_m: number | null; dem_vertical_datum: string | null; valid_observation_count: number; confidence: string; distance_km: number };
type Result = { monthly: Row[]; stations: Station[]; aoi_reference: { latitude: number; longitude: number }; source: { name: string; url: string; method: string } };
const seasons = [{name:"WN", months:[1,2]}, {name:"SM", months:[3,4,5]}, {name:"MO", months:[6,7,8,9]}, {name:"PM", months:[10,11,12]}];
const SEASON_COLORS: Record<string, string> = { WN: "#245c45", SM: "#27a69a", MO: "#6f9f72", PM: "#9a725b" };
const fmt = (n: number | null | undefined, unit: "mbgl" | "amsl") => n == null || !Number.isFinite(n) ? "Insufficient Data" : `${n.toFixed(2)} ${unit === "mbgl" ? "m bgl" : "m EGM96"}`;
const dataExtent = (values: (number | null | undefined)[]) => {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  if (!valid.length) return ["auto", "auto"] as [string, string];
  const min = Math.min(...valid), max = Math.max(...valid);
  if (min === max) {
    const pad = Math.max(Math.abs(min) * 0.02, 0.1);
    return [Math.round((min - pad) * 100) / 100, Math.round((max + pad) * 100) / 100] as [number, number];
  }
  return [min, max] as [number, number];
};

export default function GroundwaterPanel({ geometry, startYear, endYear, onMapDataChange }: { geometry: any; startYear: number | ""; endYear: number | ""; onMapDataChange?: (value: any) => void }) {
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [mapError, setMapError] = useState("");
  const [unit, setUnit] = useState<"mbgl" | "amsl">("mbgl");
  const request = async (refresh = false) => {
    if (!geometry || (refresh && (!startYear || !endYear))) return;
    setBusy(true); setError(""); setMessage("");
    try {
      const body = refresh ? { geometry, start_year: startYear, end_year: endYear } : { geometry };
      const response = await post<any>(refresh ? "/api/groundwater/refresh" : "/api/groundwater/query", body);
      setResult(response.result ?? response);
      if (refresh) setMessage(`Updated ${response.observations_updated} observations from ${response.districts} nearby districts; ${response.elevation_sampling?.sampled ?? 0} station elevations sampled, ${response.elevation_sampling?.missing ?? 0} unavailable, ${response.failed_requests ?? 0} WRIS request group(s) failed.`);
    } catch (e) { setError(e instanceof Error ? e.message : "Groundwater data could not be loaded."); }
    finally { setBusy(false); }
  };
  useEffect(() => { void request(false); }, [geometry]); // eslint-disable-line react-hooks/exhaustive-deps
  const monthly = result?.monthly ?? [];
  const years = monthly.map(row => Number(row.month.slice(0,4))).filter(Number.isFinite);
  const year = years.length ? Math.max(...years) : Number(endYear) || new Date().getFullYear();
  const stationRows = useMemo(() => (result?.stations ?? []).filter(row => row.distance_km <= 10), [result]);
  const missingElevationStations = new Set((result?.stations ?? []).filter(row => row.dem_elevation_m == null).map(row => row.station_id)).size;
  const valueFor = (row: Row) => unit === "mbgl" ? row.groundwater_mbgl_idw : row.groundwater_elevation_idw;
  const stationValue = (row: Station) => unit === "mbgl" ? row.groundwater_mbgl : row.groundwater_elevation_m;
  const seasonal = useMemo(() => seasons.map(season => {
    const values = monthly.filter(row => season.months.includes(Number(row.month.slice(5,7)))).map(valueFor).filter((value): value is number => value != null);
    return { season: season.name, value: values.length >= 2 ? values.reduce((sum,value) => sum + Number(value), 0) / values.length : null, months: values.length };
  }), [monthly, unit]);
  const seasonalTrend = useMemo(() => [...new Set((result?.monthly ?? []).map(row => Number(row.month.slice(0,4))))].sort((a,b)=>a-b).map(y => {
    const output: Record<string, any> = { year: y };
    for (const season of seasons) {
      const values = (result?.monthly ?? []).filter(row => Number(row.month.slice(0,4)) === y && season.months.includes(Number(row.month.slice(5,7)))).map(valueFor).filter((value): value is number => value != null);
      output[season.name] = values.length >= 2 ? values.reduce((sum,value) => sum + Number(value), 0) / values.length : null;
    }
    return output;
  }), [result, unit]);
  const annualValues = monthly.filter(row => Number(row.month.slice(0,4)) === year).map(valueFor).filter((value): value is number => value != null);
  const annual = annualValues.length >= 9 ? annualValues.reduce((sum, value) => sum + value, 0) / annualValues.length : null;
  const annualByYear = new Map<number, number>();
  const yearMeans = [...new Set((result?.monthly ?? []).map(row => Number(row.month.slice(0,4))))].map(y => {
    const values = (result?.monthly ?? []).filter(row => Number(row.month.slice(0,4)) === y && valueFor(row) != null).map(row => Number(valueFor(row)));
    if (values.length >= 9) annualByYear.set(y, values.reduce((sum, value) => sum + value, 0) / values.length);
    return y;
  });
  const baseYear = annualByYear.has(2017) ? 2017 : yearMeans.find(y => annualByYear.has(y));
  const baseValue = baseYear == null ? null : annualByYear.get(baseYear) ?? null;
  const change = annual != null && baseValue != null ? annual - baseValue : null;
  const selectedSeason = (highest: boolean) => seasonal.filter((row): row is { season: string; value: number; months: number } => row.value != null).reduce<any>((best, row) => !best || (highest ? row.value > best.value : row.value < best.value) ? row : best, null);
  const driest = selectedSeason(unit === "mbgl"), wettest = selectedSeason(unit !== "mbgl");
  const stationChart = monthly.map(row => {
    const output: Record<string, any> = { month: row.month, "AOI IDW average": valueFor(row) };
    for (const station of stationRows) if (station.month === row.month) output[`station:${station.station_id}`] = stationValue(station);
    return output;
  });
  const stationIds = [...new Set(stationRows.map(row => row.station_id))];
  const stationSummaries = useMemo(() => {
    const grouped = new Map<string, Station[]>();
    for (const row of stationRows) grouped.set(row.station_id, [...(grouped.get(row.station_id) ?? []), row]);
    return [...grouped.entries()].map(([station_id, records]) => {
      const first = records[0];
      const recordYears = records.map(row => Number(row.month.slice(0,4)));
      return { station_id, station_name: first.station_name || first.station_code, agency: first.agency, latitude: first.latitude, longitude: first.longitude, distance_km: first.distance_km,
        first_year: Math.min(...recordYears), last_year: Math.max(...recordYears), monthly_records: records.length };
    }).sort((a,b) => a.station_name.localeCompare(b.station_name));
  }, [stationRows]);
  const chartDomain = dataExtent(stationChart.flatMap(row => Object.entries(row).filter(([key]) => key !== "month").map(([, value]) => value as number | null)));
  const seasonalDomain = dataExtent(seasonalTrend.flatMap(row => seasons.map(season => row[season.name] as number | null)));
  useEffect(() => {
    if (!onMapDataChange) return;
    let cancelled = false;
    if (!geometry || !result) { onMapDataChange(null); return; }
    if (!monthly.length) { onMapDataChange(null); return; }
    setMapError("");
    const stations = stationSummaries;
    onMapDataChange({ stations });
    void groundwaterPreview({ geometry, year, unit }).then(image => {
      if (cancelled) { URL.revokeObjectURL(image.url); return; }
      onMapDataChange({ ...image, year, unit: unit === "mbgl" ? "m bgl" : "m EGM96", stations });
    }).catch(reason => {
      if (cancelled) return;
      onMapDataChange(null);
      setMapError(reason instanceof Error ? reason.message : "Could not build annual groundwater map.");
    });
    return () => { cancelled = true; };
  }, [geometry, result, monthly.length, stationSummaries, year, unit, onMapDataChange]);
  return <div className="groundwater-results">
    <div className="groundwater-controls">
      <div className="segmented" role="group" aria-label="Groundwater unit">
        <button className={unit === "mbgl" ? "selected" : ""} onClick={() => setUnit("mbgl")}>m bgl</button>
        <button className={unit === "amsl" ? "selected" : ""} onClick={() => setUnit("amsl")}>m AMSL / EGM96</button>
      </div>
      <button className="secondary" disabled={busy || !geometry} onClick={() => void request(true)}>{busy ? "Loading…" : "Refresh India‑WRIS data"}</button>
    </div>
    {unit === "amsl" && <div className="notice">Groundwater elevation uses station groundwater depth and TerraPulse’s existing GEM‑15 DTM. The vertical reference is EGM96; this is indicative elevation, not survey-grade AMSL. {missingElevationStations} station(s) are excluded from elevation interpolation because a valid DEM sample is unavailable.</div>}
    {error && <div className="error-banner" role="alert">{error}</div>}{mapError && <div className="error-banner" role="status">Annual map: {mapError}</div>}{message && <p className="muted">{message}</p>}
    {!geometry && <div className="climate-placeholder"><h4>Select an AOI</h4><p>Groundwater uses the centroid of the current AOI.</p></div>}
    {geometry && <>
      <div className="kpis groundwater-kpis">
        <div className="kpi"><b>{fmt(annual,unit)}</b><span>Annual AOI IDW average · {year} · {annualValues.length}/12 valid months</span></div>
        <div className="kpi"><b>{change == null ? "Insufficient Data" : `${change > 0 ? "+" : ""}${change.toFixed(2)} ${unit === "mbgl" ? "m bgl" : "m EGM96"}`}</b><span>{change == null ? "Change from base year requires valid annual averages" : `${unit === "mbgl" ? change > 0 ? "Deeper" : "Shallower" : change > 0 ? "Higher elevation" : "Lower elevation"} than ${baseYear} · latest available year ${year}`}</span></div>
        <div className="kpi"><b>{driest ? `${driest.season} · ${fmt(driest.value,unit)}` : "Insufficient Data"}</b><span>Driest groundwater season · at least 2 valid months</span></div>
        <div className="kpi"><b>{wettest ? `${wettest.season} · ${fmt(wettest.value,unit)}` : "Insufficient Data"}</b><span>Wettest groundwater season · at least 2 valid months</span></div>
      </div>
      <ExpandableChart className="chartbox" title="Seasonal Average Groundwater Level"><h4>Seasonal Average Groundwater Level</h4><div style={{height:240,width:"100%"}}><ResponsiveContainer><LineChart data={seasonalTrend} margin={{left:12,right:18,top:8,bottom:12}}><CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3"/><XAxis dataKey="year"/><YAxis domain={seasonalDomain} reversed={unit === "mbgl"} label={{value:unit === "mbgl" ? "Groundwater depth (m bgl)" : "Groundwater elevation (m EGM96)",angle:-90,position:"insideLeft"}}/><Tooltip formatter={(value:any, name:any) => [`${fmt(Number(value),unit)}`, name]}/><Legend/>{seasons.map((season)=><Line key={season.name} dataKey={season.name} name={season.name} stroke={SEASON_COLORS[season.name]} strokeWidth={2} connectNulls={false} type="linear"/>)}</LineChart></ResponsiveContainer></div><p className="muted">WN, SM, MO, and PM seasonal means require two valid monthly AOI estimates.</p></ExpandableChart>
      <ExpandableChart className="chartbox" title="Monthly Groundwater Levels — Monitoring Stations"><h4>Monthly Groundwater Levels — Monitoring Stations</h4><div style={{height:300,width:"100%"}}><ResponsiveContainer><LineChart data={stationChart} margin={{left:12,right:18,top:8,bottom:12}}><CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3"/><XAxis dataKey="month" tick={{fontSize:10}}/><YAxis domain={chartDomain} reversed={unit === "mbgl"} label={{value:unit === "mbgl" ? "Groundwater depth (m bgl)" : "Groundwater elevation (m EGM96)",angle:-90,position:"insideLeft"}}/><Tooltip/><Legend/><Line dataKey="AOI IDW average" stroke="#143f35" strokeWidth={3} dot={false} connectNulls={false}/>{stationIds.map((id,index)=>{const station=stationRows.find(row=>row.station_id===id)!;return <Line key={id} dataKey={`station:${id}`} name={`${station.station_code} (${station.agency})`} stroke={`hsl(${(index*67)%360} 42% 52%)`} strokeWidth={1} dot={false} connectNulls={false}/>})}</LineChart></ResponsiveContainer></div><p className="muted" style={{fontSize: 11}}>All cached months are shown in chronological order. Hover for station code and month. Station gaps are kept disconnected. The AOI line uses 5 km selection, falling back to 10 km when fewer than three stations are within 5 km.</p></ExpandableChart>
      <ExpandableChart className="chartbox" title="Groundwater Stations"><h4>Groundwater Stations</h4><div className="groundwater-stations" role="table" aria-label="Groundwater station annual coverage"><div role="row" className="groundwater-station-row header"><span>Station name</span><span>Agency</span><span>Distance</span><span>Year range</span><span>Monthly records</span></div>{stationSummaries.map(station=><div role="row" className="groundwater-station-row" key={station.station_id}><span>{station.station_name}</span><span>{station.agency}</span><span>{station.distance_km.toFixed(1)} km</span><span>{station.first_year}–{station.last_year}</span><span>{station.monthly_records}</span></div>)}{!stationSummaries.length&&<p className="muted">No stations within 10 km of this AOI centroid.</p>}</div></ExpandableChart>
      <div className="climate-method"><b>Source and method</b><p><a href={result?.source.url ?? "https://indiawris.gov.in"} target="_blank" rel="noreferrer">India-WRIS Ground Water Level</a>. Records are cached in TerraPulse SQLite. HGZ values are retained, GGZ values are sign-converted, and contradictory signs and other datatype codes are excluded. Station elevation uses a 3×3 pixel median sampled from TerraPulse’s existing GEM-15 cache; stations without a valid DEM sample are excluded from EGM96 IDW. AOI reference: centroid {result?.aoi_reference.latitude.toFixed(5)}, {result?.aoi_reference.longitude.toFixed(5)}. {result?.source.method}</p></div>
    </>}
  </div>;
}
