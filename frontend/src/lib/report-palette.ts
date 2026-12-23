/** Shared semantic colours used by analysis panels and the printable report. */
export const SEASON_PALETTES = {
  groundwater: { WN: "#245c45", SM: "#27a69a", MO: "#6f9f72", PM: "#9a725b" },
  vegetation: { WN: "#245c45", SM: "#27a69a", MO: "#6f9f72", PM: "#9ab78b" },
  water: { WN: "#075985", SM: "#0284c7", MO: "#38bdf8", PM: "#7dd3fc" },
} as const;

export const VEGETATION_INTENSITY = [
  { key: "no_season_km2", label: "No season", color: "#d9c99d" },
  { key: "single_season_km2", label: "Single season", color: "#c7dfa3" },
  { key: "double_seasons_km2", label: "Double seasons", color: "#8fbd68" },
  { key: "triple_seasons_km2", label: "Triple seasons", color: "#4b965e" },
  { key: "all_year_km2", label: "All year", color: "#185c3a" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
] as const;

/* Kharif / Rabi / Zaid combinations on cropland (backend crop_intensity.AGRI_COMBINATION_ITEMS: same keys, order,
   labels and colours). The eight combinations fill two legend rows of four; "No data" is listed after them. */
export const AGRI_CROP_COMBINATIONS = [
  { key: "no_crop_km2", label: "No crop", color: "#ece7dc" },
  { key: "rabi_only_km2", label: "Rabi only", color: "#f2c14e" },
  { key: "zaid_only_km2", label: "Zaid only", color: "#ee9cc4" },
  { key: "kharif_only_km2", label: "Kharif only", color: "#8fd175" },
  { key: "rabi_zaid_km2", label: "Rabi + Zaid", color: "#e0701b" },
  { key: "kharif_rabi_km2", label: "Rabi + Kharif", color: "#1a7a33" },
  { key: "kharif_zaid_km2", label: "Zaid + Kharif", color: "#b0306e" },
  { key: "all_three_km2", label: "Rabi + Zaid + Kharif", color: "#5b2a86" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
] as const;

/** Month names of a season, e.g. [11, 12, 1, 2] -> "Nov–Feb". */
export function seasonMonthRange(months: readonly number[] | undefined) {
  if (!months?.length) return "";
  const names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return months.length === 1 ? names[months[0] - 1] : `${names[months[0] - 1]}–${names[months[months.length - 1] - 1]}`;
}

export const WATER_INTENSITY = [
  { key: "intensity_0_km2", label: "No seasons", color: "#d9c99d" },
  { key: "intensity_1_km2", label: "Single season", color: "#c6dbef" },
  { key: "intensity_2_km2", label: "Double seasons", color: "#6baed6" },
  { key: "intensity_3_km2", label: "Triple seasons", color: "#2171b5" },
  { key: "intensity_4_km2", label: "All Year", color: "#08306b" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
] as const;

export const VEGETATION_MONTHLY_COVERAGE = {
  high: { label: ">90% AOI coverage", color: "#245c45" },
  partial: { label: "Some coverage (<90%)", color: "#d9c99d" },
  none: { label: "No valid observations", color: "#aeb7b1" },
} as const;
export const WATER_MONTHLY_COVERAGE = {
  high: { label: ">90% AOI coverage", color: "#075985" },
  partial: { label: "Some coverage (<90%)", color: "#38bdf8" },
  none: { label: "No valid observations", color: "#cbd5e1" },
} as const;

export const TWI_THRESHOLD_COLORS = ["#6baed6", "#2171b5", "#08306b"] as const;
export const CLIMATE_CHART_COLORS = {
  rainfall: "#2586a6",
  temperatureMean: "#c87943",
  temperatureMaximum: "#c75447",
  temperatureMinimum: "#5486b3",
  soilMoisture: "#5b8f61",
} as const;
export const groundwaterStationColor = (index: number) => `hsl(${(index * 67) % 360} 42% 52%)`;

/* Change in crops per year between two agricultural years (report section 5.4; backend crop_change: same labels and
   colours). Teal = more / gained, brown = fewer / lost, purple = season shift, greys = unchanged. */
export const CROP_CHANGE_CLASSES = [
  { label: "More crops per year", color: "#1b9e9a" },
  { label: "Fewer crops per year", color: "#9c5b22" },
  { label: "Same number of crops, different seasons", color: "#7b4fa6" },
  { label: "No change", color: "#d9d9d9" },
] as const;
export const CROP_SEASON_CHANGE_CLASSES = [
  { label: "Gained (green in last year only)", color: "#1b9e9a" },
  { label: "Lost (green in first year only)", color: "#9c5b22" },
  { label: "Green in both years", color: "#6b6b6b" },
  { label: "Green in neither year", color: "#d9d9d9" },
] as const;
export const CROP_CHANGE_NO_DATA = { label: "No data in one or both years (cropland)", color: "#111111" } as const;
