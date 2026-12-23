import { describe, expect, it } from "vitest";
import { parentLookup, withParentNames, type ParentNamesFile } from "./lib/boundary-parents";

const file: ParentNamesFile = {
  format: 1,
  states: ["West Bengal", "Odisha"],
  districts: [["Medinipur West", 0], ["Baleshwar", 1]],
  subdistricts: { "3320": ["Kharagpur - II", 0], "3400": ["Jaleswar", 1], "9": [null, 1] },
};

describe("village parent names", () => {
  const lookup = parentLookup(file);

  it("resolves a sub-district tp_id to the same three names the popup showed before", () => {
    expect(lookup("3320")).toEqual({ subdistrict_name: "Kharagpur - II", district_name: "Medinipur West", state_name: "West Bengal" });
    expect(lookup(3400)).toEqual({ subdistrict_name: "Jaleswar", district_name: "Baleshwar", state_name: "Odisha" });
    expect(lookup("9")).toEqual({ subdistrict_name: null, district_name: "Baleshwar", state_name: "Odisha" });
    expect(lookup("missing")).toBeNull();
    expect(lookup(null)).toBeNull();
  });

  it("adds parent names to village properties that carry parent_tp_id", () => {
    const props = { tp_id: "589172", town_village_name: "Kaliara", parent_tp_id: "3320" };
    expect(withParentNames(props, lookup)).toEqual({
      ...props, subdistrict_name: "Kharagpur - II", district_name: "Medinipur West", state_name: "West Bengal",
    });
  });

  it("leaves older archives' properties (names already on the feature) unchanged", () => {
    const old = { tp_id: "1", town_village_name: "Kaliara", subdistrict_name: "Kharagpur - II", district_name: "D", state_name: "S" };
    expect(withParentNames(old, lookup)).toBe(old);
    expect(withParentNames({ parent_tp_id: "3320" }, null)).toEqual({ parent_tp_id: "3320" });
  });

  it("rejects an unknown file format", () => {
    expect(() => parentLookup({ format: 2 } as unknown as ParentNamesFile)).toThrow();
  });
});
