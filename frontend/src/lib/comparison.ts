export function previousYearPeriod(kind: string, period: string): string {
  if (kind === "class" || kind === "season") {
    const match = /^(\d{4})-(.+)$/.exec(period);
    if (match) return `${Number(match[1]) - 1}-${match[2]}`;
  } else if (kind === "annual" && /^\d{4}$/.test(period)) {
    return String(Number(period) - 1);
  }
  return "";
}

export function comparisonLeftCandidates(kind: string, periods: string[], rightPeriod: string): string[] {
  const rightIndex = periods.indexOf(rightPeriod);
  if (rightIndex < 0) return [];
  const previousYear = previousYearPeriod(kind, rightPeriod);
  return [...new Set([previousYear, ...periods.slice(0, rightIndex).reverse()])]
    .filter(period => period && period !== rightPeriod && periods.includes(period));
}

export async function findAvailablePeriod(
  candidates: string[],
  isAvailable: (period: string) => Promise<boolean>,
): Promise<string> {
  for (const period of candidates) {
    if (await isAvailable(period)) return period;
  }
  return "";
}
