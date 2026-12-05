export const dataExtent = (values: (number | null | undefined)[]) => {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  if (!valid.length) return [0, 1] as [number, number];
  const min = Math.min(...valid), max = Math.max(...valid);
  const pad = min === max ? Math.max(Math.abs(min) * 0.02, 0.1) : Math.max((max - min) * 0.1, 0.01);
  return [min < 0 ? min - pad : Math.max(0, min - pad), Math.max(0.1, max + pad)] as [number, number];
};

export function groundwaterAxis(values: (number | null | undefined)[]) {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  const [low, high] = dataExtent(valid);
  const broken = valid.length > 0 && low > high * 0.25;
  const encode = (value: number) => !broken ? value : value < low ? value / low * 0.2 : 0.2 + 0.8 * (value - low) / (high - low);
  const decode = (value: number) => !broken ? value : value < 0.2 ? value * low / 0.2 : low + (value - 0.2) * (high - low) / 0.8;
  const floor = Math.min(0, low);
  return { broken, encode, decode, domain: [broken ? 0 : floor, broken ? 1 : high] as [number, number],
    ticks: broken ? [0, 0.1, 0.2, 0.4, 0.6, 0.8, 1] : Array.from({ length: 5 }, (_, index) => floor + (high - floor) * index / 4) };
}
