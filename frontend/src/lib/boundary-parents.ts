/** Sub-district names for village popups, from the archive's <version>.parents.json. */
export interface ParentNamesFile {
  format: 1;
  states: (string | null)[];
  districts: [string | null, number][];
  subdistricts: Record<string, [string | null, number]>;
}

export interface ParentNames {
  subdistrict_name: string | null;
  district_name: string | null;
  state_name: string | null;
}

export type ParentLookup = (parentTpId: unknown) => ParentNames | null;

export function parentLookup(file: ParentNamesFile): ParentLookup {
  if (file?.format !== 1 || !file.subdistricts) throw new Error("Unsupported sub-district names file");
  return parentTpId => {
    if (parentTpId == null) return null;
    const sub = file.subdistricts[String(parentTpId)];
    if (!sub) return null;
    const district = file.districts[sub[1]];
    return {
      subdistrict_name: sub[0],
      district_name: district?.[0] ?? null,
      state_name: district ? file.states[district[1]] ?? null : null,
    };
  };
}

/** Feature properties for the popup. Villages in newer archives carry only parent_tp_id, so their
 * parent names are added from the lookup; older archives carry the names directly and pass through. */
export function withParentNames(properties: Record<string, unknown>, lookup: ParentLookup | null): Record<string, unknown> {
  if (!("parent_tp_id" in properties) || !lookup) return properties;
  const names = lookup(properties.parent_tp_id);
  return names ? { ...properties, ...names } : properties;
}
