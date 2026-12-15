import { describe, expect, it } from "vitest";
import { buildCanvas, parseItinerary } from "../canvas";
import type { ActivityState } from "../activity-reducer";

const act = (steps: ActivityState["steps"]): ActivityState => ({ steps, done: true, status: "complete" });
const weather = JSON.stringify({ city: "Panjim", days: [{ date: "2026-10-24", tmax: 30, tmin: 24, rain_pct: 88, code: 95 }] });

describe("parseItinerary", () => {
  it("splits markdown-heading days and stops at the next non-day heading", () => {
    const it = parseItinerary(
      "# Goa getaway\nIntro line\n\n## Day 1 — Old Goa\n- Basilica\n- Lunch\n\n## Day 2: Beaches\n- Baga\n\n## Budget\nTotal ₹15k"
    );
    expect(it.intro).toBe("# Goa getaway\nIntro line");
    expect(it.days.map((d) => [d.n, d.title])).toEqual([[1, "Old Goa"], [2, "Beaches"]]);
    expect(it.days[0].body).toBe("- Basilica\n- Lunch");
    expect(it.outro).toBe("## Budget\nTotal ₹15k");
  });

  it("handles bold day labels", () => {
    const it = parseItinerary("**Day 1 (Sat):**\n- Fort\n**Day 2:**\n- Lake");
    expect(it.days.map((d) => d.n)).toEqual([1, 2]);
    expect(it.days[1].body).toBe("- Lake");
  });

  it("no days → everything is intro", () => {
    const it = parseItinerary("Goa is lovely in winter.");
    expect(it.days).toEqual([]);
    expect(it.intro).toBe("Goa is lovely in winter.");
  });
});

describe("buildCanvas", () => {
  it("null for small talk", () => {
    expect(buildCanvas(undefined, "Hello! Where to?")).toBeNull();
  });

  it("tabs follow available content; errors and duplicates dropped", () => {
    const c = buildCanvas(act([
      { kind: "tool", id: "w", tool: "weather_forecast", args: { city: "Goa" }, status: "done", result: weather },
      { kind: "tool", id: "w2", tool: "weather_forecast", args: { city: "Goa" }, status: "done", result: weather },
      { kind: "tool", id: "n", tool: "nearby_places", args: {}, status: "done", result: JSON.stringify({ error: "502" }) },
      { kind: "tool", id: "b", tool: "budget_calc", args: {}, status: "done", result: JSON.stringify({ grand_total: 9000 }) },
    ]), "## Day 1\n- Fort");
    expect(c?.tabs).toEqual(["itinerary", "weather", "budget"]);
    expect(c?.weather).toHaveLength(1);
    expect(c?.title).toBe("Trip · Panjim");
  });
});
