import { CLIMATE_PARAMETERS } from "./climatology/parameters";

export class ApiError extends Error { constructor(public code: string, message: string, public http: number) { super(message); } }
async function parse(r: Response) {
  if (r.ok) return r;
  let code = "error", msg = `Request failed (${r.status})`;
  try { const j = await r.json(); const d = j.detail; if (d && typeof d === "object" && !Array.isArray(d)) { code = d.code ?? code; msg = d.message ?? msg; } else if (Array.isArray(d)) { code = "invalid_request"; msg = "Invalid input: " + d.map((x: any) => (x.loc || []).slice(-1) + " " + x.msg).join("; "); } } catch { /* non-JSON */ }
  throw new ApiError(code, msg, r.status);
}
export async function get<T = any>(path: string): Promise<T> { return (await parse(await fetch(path))).json(); }
export async function searchPlaces<T = any>(query: string): Promise<T> {
  return (await parse(await fetch(`/api/geocode?q=${encodeURIComponent(query)}`))).json();
}
export async function post<T = any>(path: string, body?: unknown): Promise<T> {
  return (await parse(await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) }))).json();
}
export async function analyzeClimate<T = any>(body: { geometry: unknown; start_date: string; end_date: string }): Promise<T> {
  const precipitation = CLIMATE_PARAMETERS.find(parameter => parameter.id === "precipitation");
  return post<T>(precipitation?.endpoint ?? "/api/climatology/open-meteo", body);
}
export async function upload<T = any>(path: string, file: File): Promise<T> {
  const f = new FormData(); f.append("file", file); return (await parse(await fetch(path, { method: "POST", body: f }))).json();
}
export async function preview(id: string, layer: string) {
  const r = await parse(await fetch(`/api/analyses/${id}/preview?layer=${encodeURIComponent(layer)}`)); const blob = await r.blob();
  return { url: URL.createObjectURL(blob), bounds: JSON.parse(r.headers.get("X-Bounds")!) as [[number, number], [number, number]], legend: JSON.parse(r.headers.get("X-Legend")!) };
}

