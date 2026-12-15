import type { ActivityState } from "./activity-reducer";
import { parseResult } from "./parts";
import type { Step } from "./types";

/* Places the tools actually returned (nearby_places), so the answer's [[Place]]
   names become verified chips and a photo carousel — never for invented names. */

export interface PlaceInfo {
  name: string;
  kind: string;
  lat?: number | null;
  lon?: number | null;
  url?: string;
  image?: string;
}

export type PlaceIndex = Map<string, PlaceInfo>;

export const placeKey = (name: string) =>
  name.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

function flatTools(steps: Step[]): Extract<Step, { kind: "tool" }>[] {
  return steps.flatMap((s) =>
    s.kind === "tool" ? [s] : s.kind === "subagent" ? flatTools(s.children) : []
  );
}

export function buildPlaceIndex(activity: ActivityState | undefined): PlaceIndex {
  const idx: PlaceIndex = new Map();
  for (const t of flatTools(activity?.steps ?? [])) {
    if (t.tool !== "nearby_places" || t.status !== "done") continue;
    const data = parseResult(t.result);
    const kind = String(data?.kind ?? (t.args as { kind?: string })?.kind ?? "place");
    for (const p of (Array.isArray(data?.places) ? data!.places : []) as PlaceInfo[]) {
      if (p?.name && !idx.has(placeKey(p.name))) idx.set(placeKey(p.name), { ...p, kind });
    }
  }
  return idx;
}

/** [[Amber Fort]] → a markdown link the renderer turns into a place chip. */
export function linkPlaces(text: string): string {
  return (text || "").replace(/\[\[([^\[\]\n]{1,80})\]\]/g, (_m, name: string) =>
    `[${name.trim()}](#place=${encodeURIComponent(name.trim())})`
  );
}

/** Plain text for copy/export: [[Name]] → Name. */
export const unlinkPlaces = (text: string) => (text || "").replace(/\[\[([^\[\]\n]{1,80})\]\]/g, "$1");

/** Known places in the order the answer first mentions them (bracketed or plain). */
export function mentionedPlaces(text: string, idx: PlaceIndex): PlaceInfo[] {
  const hay = placeKey(unlinkPlaces(text));
  const hits: { at: number; p: PlaceInfo }[] = [];
  idx.forEach((p, key) => {
    const at = key.length >= 3 ? hay.indexOf(key) : -1;
    if (at >= 0) hits.push({ at, p });
  });
  return hits.sort((a, b) => a.at - b.at).map((h) => h.p);
}
