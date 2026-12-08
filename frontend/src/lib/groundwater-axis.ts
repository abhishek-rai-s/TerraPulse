import { niceTicks } from "./format";

export const dataExtent = (values: (number | null | undefined)[]) => {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  if (!valid.length) return [0, 1] as [number, number];
  const min = Math.min(...valid), max = Math.max(...valid);
  const pad = min === max ? Math.max(Math.abs(min) * 0.02, 0.1) : Math.max((max - min) * 0.1, 0.01);
  return [min < 0 ? min - pad : Math.max(0, min - pad), Math.max(0.1, max + pad)] as [number, number];
};

export function groundwaterAxis(values: (number | null | undefined)[]) {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  const [paddedLow, paddedHigh] = dataExtent(valid);
  const broken = valid.length > 0 && paddedLow > paddedHigh * 0.25;
  // gridlines at round elevations (integers, or one decimal for very flat records)
  const levels = niceTicks(broken ? paddedLow : Math.min(0, paddedLow), paddedHigh);
  const low = levels[0], high = levels[levels.length - 1];
  const encode = (value: number) => !broken ? value : value < low ? value / low * 0.2 : 0.2 + 0.8 * (value - low) / (high - low);
  const decode = (value: number) => !broken ? value : value < 0.2 ? value * low / 0.2 : low + (value - 0.2) * (high - low) / 0.8;
  return { broken, encode, decode, domain: [broken ? 0 : low, broken ? 1 : high] as [number, number],
    ticks: broken ? [0, 0.1, ...levels.map(encode)] : levels };
}
