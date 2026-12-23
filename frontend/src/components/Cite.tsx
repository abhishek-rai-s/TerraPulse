import { LITERATURE } from "../lib/references";

export type LiteratureId = keyof typeof LITERATURE;

/** An in-text citation ("Horn, 1981") linked to the work, for dashboard panels. The report cites as plain text and
 *  lists full references in its annex instead. A work with no stable URL is shown as plain text.
 *  `label` replaces the visible text, e.g. just the year in "Tao et al. (2024)". */
export function Cite({ id, linked = true, label }: { id: LiteratureId; linked?: boolean; label?: string }) {
  const ref = LITERATURE[id] as { cite?: string; name?: string; text: string; url?: string };
  const text = label ?? ref.cite ?? ref.name ?? String(id);
  if (!linked || !ref.url) return <>{text}</>;
  return <a href={ref.url} target="_blank" rel="noopener noreferrer" title={ref.text}>{text}</a>;
}
