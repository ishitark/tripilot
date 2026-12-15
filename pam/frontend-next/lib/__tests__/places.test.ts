import { describe, expect, it } from "vitest";
import { buildPlaceIndex, linkPlaces, mentionedPlaces, placeKey, unlinkPlaces } from "../places";
import type { ActivityState } from "../activity-reducer";

const act: ActivityState = {
  done: true, status: "complete",
  steps: [
    { kind: "tool", id: "n1", tool: "nearby_places", args: { city: "Jaipur", kind: "fort" }, status: "done",
      result: JSON.stringify({ kind: "fort", places: [
        { name: "Amber Fort", lat: 26.98, lon: 75.85, url: "osm", image: "img1" },
        { name: "Nahargarh Fort", lat: 26.93, lon: 75.81, url: "osm2" },
      ] }) },
    { kind: "tool", id: "n2", tool: "nearby_places", args: { kind: "restaurant" }, status: "done",
      result: JSON.stringify({ error: "502" }) },
  ],
};

describe("places", () => {
  it("indexes only real tool results, with their kind", () => {
    const idx = buildPlaceIndex(act);
    expect([...idx.keys()]).toEqual(["amber fort", "nahargarh fort"]);
    expect(idx.get("amber fort")).toMatchObject({ kind: "fort", image: "img1" });
  });

  it("links [[Place]] and unlinks for copy", () => {
    expect(linkPlaces("See [[Amber Fort]] → [[Hawa Mahal]]")).toBe(
      "See [Amber Fort](#place=Amber%20Fort) → [Hawa Mahal](#place=Hawa%20Mahal)"
    );
    expect(unlinkPlaces("Dinner @ [[Anokhi Cafe]]")).toBe("Dinner @ Anokhi Cafe");
  });

  it("orders mentions by first appearance and ignores unknown names", () => {
    const idx = buildPlaceIndex(act);
    const m = mentionedPlaces("Evening at [[Nahargarh Fort]], morning [[Amber Fort]], lunch [[Made Up Cafe]]", idx);
    expect(m.map((p) => p.name)).toEqual(["Nahargarh Fort", "Amber Fort"]);
    expect(placeKey("Chashme-Shahi  Garden!")).toBe("chashme shahi garden");
  });
});
