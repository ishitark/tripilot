import type { ActivityState } from "./activity-reducer";
import { parseResult } from "./parts";
import { unlinkPlaces } from "./places";
import type { Step } from "./types";

/* Trip Canvas data: everything for the side panel, derived from one assistant
   turn (its answer text + finished tool results). Pure, so it's unit-tested. */

/** Tools whose results live in the canvas tabs instead of stacking up in chat. */
export const CANVAS_TOOLS = new Set([
  "weather_forecast", "climate_typical", "budget_calc", "nearby_places", "travel_distance",
]);

export interface ItineraryDay {
  n: number;
  title: string;
  body: string;
}

export interface Itinerary {
  intro: string;
  days: ItineraryDay[];
  /** Whatever follows the last day (budget notes, tips…). */
  outro: string;
}

// "## Day 1 — Old Goa", "**Day 2 (Sat):** …", "Day 3: Beaches"
const DAY_RE = /^(?:#{1,4}\s*)?(?:\*\*)?\s*day\s*(\d+)\b\s*[:\-–—.)]?\s*(.*?)(?:\*\*)?\s*:?\s*$/i;
// Any other heading ends the current day ("## Budget", "**Tips:**").
const HEADING_RE = /^(?:#{1,4}\s+\S|\*\*[^*]+\*\*\s*:?\s*$)/;

export function parseItinerary(text: string): Itinerary {
  const lines = (text || "").split("\n");
  const intro: string[] = [];
  const outro: string[] = [];
  const days: ItineraryDay[] = [];
  let cur: { n: number; title: string; body: string[] } | null = null;
  let afterDays = false;

  for (const line of lines) {
    const m = line.trim().match(DAY_RE);
    if (m && line.trim().length < 140) {
      if (cur) days.push({ n: cur.n, title: cur.title, body: cur.body.join("\n").trim() });
      const rest = unlinkPlaces(m[2]).replace(/\*\*/g, "").replace(/^[:\-–—\s]+/, "").trim();
      cur = { n: Number(m[1]), title: rest, body: [] };
      afterDays = false;
      continue;
    }
    if (cur && HEADING_RE.test(line.trim())) {
      days.push({ n: cur.n, title: cur.title, body: cur.body.join("\n").trim() });
      cur = null;
      afterDays = true;
    }
    if (cur) cur.body.push(line);
    else if (afterDays || days.length) outro.push(line);
    else intro.push(line);
  }
  if (cur) days.push({ n: cur.n, title: cur.title, body: cur.body.join("\n").trim() });
  return { intro: intro.join("\n").trim(), days, outro: outro.join("\n").trim() };
}

function flatTools(steps: Step[]): Extract<Step, { kind: "tool" }>[] {
  return steps.flatMap((s) =>
    s.kind === "tool" ? [s] : s.kind === "subagent" ? flatTools(s.children) : []
  );
}

export interface CanvasCard {
  id: string;
  tool: string;
  data: Record<string, unknown>;
}

/** Finished canvas-tool results, identical calls collapsed. */
export function canvasCards(activity: ActivityState | undefined): CanvasCard[] {
  const seen = new Set<string>();
  const out: CanvasCard[] = [];
  for (const t of flatTools(activity?.steps ?? [])) {
    if (t.status !== "done" || !CANVAS_TOOLS.has(t.tool)) continue;
    const data = parseResult(t.result);
    if (!data || "error" in data) continue;
    const key = `${t.tool}:${JSON.stringify(t.args)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ id: t.id, tool: t.tool, data: { ...data, _args: t.args } });
  }
  return out;
}

export type CanvasTab = "itinerary" | "weather" | "budget" | "map";

export interface CanvasModel {
  title: string;
  itinerary: Itinerary;
  weather: CanvasCard[];
  budget: CanvasCard[];
  map: CanvasCard[];
  tabs: CanvasTab[];
}

function titleFor(text: string, cards: CanvasCard[]): string {
  const city = cards.map((c) => String(c.data.city ?? "")).find(Boolean);
  const h = text.split("\n").map((l) => l.trim())
    .find((l) => /^#{1,3}\s+\S/.test(l) && !DAY_RE.test(l));
  if (h) return unlinkPlaces(h).replace(/^#+\s*/, "").replace(/\*\*/g, "").slice(0, 60);
  return city ? `Trip · ${city}` : "Trip plan";
}

/** null when the turn has nothing worth a canvas (small talk, plain facts). */
export function buildCanvas(activity: ActivityState | undefined, text: string): CanvasModel | null {
  const cards = canvasCards(activity);
  const itinerary = parseItinerary(text);
  const weather = cards.filter((c) => c.tool === "weather_forecast" || c.tool === "climate_typical");
  const budget = cards.filter((c) => c.tool === "budget_calc");
  const map = cards.filter((c) => c.tool === "nearby_places" || c.tool === "travel_distance");
  const tabs: CanvasTab[] = [];
  if (itinerary.days.length) tabs.push("itinerary");
  if (weather.length) tabs.push("weather");
  if (budget.length) tabs.push("budget");
  if (map.length) tabs.push("map");
  if (!tabs.length) return null;
  return { title: titleFor(text, cards), itinerary, weather, budget, map, tabs };
}
