import type { ThreadMessageLike } from "@assistant-ui/react";
import type { ActivityState } from "./activity-reducer";
import type { Source, Step } from "./types";

type Part = Exclude<ThreadMessageLike["content"], string>[number];

/** Tool names for activity steps that aren't real backend tools. */
export const SUBAGENT_TOOL = "task";
export const PLAN_TOOL = "write_todos";

/** Tools whose results get a rich card under the answer (components/tools/ToolCards.tsx). */
export const CARD_TOOLS = new Set([
  "weather_forecast", "climate_typical", "budget_calc", "nearby_places", "travel_distance",
  "book_hotel", "book_cab", "create_packing_list", "export_itinerary", "create_calendar_file",
  "save_trip",
]);

const MAX_SOURCES = 6;

function jsonArgs(v: unknown): Record<string, never> {
  return (v && typeof v === "object" && !Array.isArray(v) ? v : {}) as Record<string, never>;
}

/** Tool results arrive as JSON strings (truncated at 2k chars server-side) or objects. */
export function parseResult(r: unknown): Record<string, unknown> | null {
  let v = r;
  if (typeof v === "string") {
    try { v = JSON.parse(v); } catch { return null; }
  }
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function timing(s: { startMs?: number; endMs?: number }) {
  return s.startMs === undefined ? undefined : { startedAt: s.startMs, completedAt: s.endMs };
}

/**
 * One activity step → one assistant-ui part. The full Step rides along as the
 * part's `artifact` so tool UIs render exactly what the timeline showed.
 * `result` stays undefined while running (and for pending approvals) so
 * assistant-ui reports the call as in-progress / awaiting the user.
 */
function stepToPart(s: Step): Part {
  switch (s.kind) {
    case "thinking":
      return { type: "reasoning", text: s.text };
    case "tool":
      return {
        type: "tool-call", toolCallId: s.id, toolName: s.tool, args: jsonArgs(s.args),
        result: s.status === "running" ? undefined : (s.result ?? s.error ?? ""),
        isError: s.status === "error", artifact: s, timing: timing(s),
      };
    case "subagent":
      return {
        type: "tool-call", toolCallId: s.id, toolName: SUBAGENT_TOOL,
        args: jsonArgs({ name: s.name, task: s.task }),
        result: s.status === "running" ? undefined : "", artifact: s,
      };
    case "plan":
      return {
        type: "tool-call", toolCallId: s.id, toolName: PLAN_TOOL,
        args: jsonArgs({ todos: s.todos }), result: "", artifact: s,
      };
    case "approval":
      return {
        type: "tool-call", toolCallId: s.id, toolName: s.tool, args: jsonArgs(s.args),
        result: s.status === "pending" ? undefined : s.status, artifact: s,
      };
  }
}

function flatTools(steps: Step[]): Extract<Step, { kind: "tool" }>[] {
  return steps.flatMap((s) =>
    s.kind === "tool" ? [s] : s.kind === "subagent" ? flatTools(s.children) : []
  );
}

/** Deduped source links from every tool step (sub-agents included). */
export function collectSources(steps: Step[]): Source[] {
  const seen = new Set<string>();
  const out: Source[] = [];
  for (const t of flatTools(steps)) {
    for (const src of t.sources ?? []) {
      if (src.url && !seen.has(src.url)) {
        seen.add(src.url);
        out.push(src);
      }
    }
  }
  return out;
}

/** One card per finished card-tool call (identical calls collapse to one). */
function cardParts(steps: Step[]): Part[] {
  const seen = new Set<string>();
  const out: Part[] = [];
  for (const t of flatTools(steps)) {
    if (t.status !== "done" || !CARD_TOOLS.has(t.tool)) continue;
    const data = parseResult(t.result);
    if (!data || "error" in data) continue;
    const key = `${t.tool}:${JSON.stringify(t.args)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ type: `data-${t.tool}`, id: t.id, data: { ...data, _args: t.args } });
  }
  return out;
}

/**
 * Activity steps first (one contiguous chain-of-thought group), then the answer
 * text, then source links and result cards. Sources/cards wait until the run is
 * done so they don't jump around while the answer streams in above them.
 */
export function activityToParts(activity: ActivityState | undefined, text: string): Part[] {
  const steps = activity?.steps ?? [];
  // Plan first, like the old timeline (it rendered above the tool rows).
  const ordered = [...steps.filter((s) => s.kind === "plan"), ...steps.filter((s) => s.kind !== "plan")];
  const parts = ordered.map(stepToPart);
  (activity?.notices ?? []).forEach((n, i) => {
    if (n.message) parts.push({ type: "data-notice", id: `notice-${i}`, data: { ...n } });
  });
  // In plan mode the answer *is* the plan: show it once, in the plan card.
  const planText = activity?.plan?.plan?.trim();
  if (text && text.trim() !== planText) parts.push({ type: "text", text });
  if (activity?.plan?.plan) {
    parts.push({ type: "data-plan", id: activity.plan.id, data: { ...activity.plan } });
  }
  if (activity?.question?.question) {
    parts.push({ type: "data-ask", id: activity.question.id, data: { ...activity.question } });
  }
  if (activity?.done) {
    for (const s of collectSources(steps).slice(0, MAX_SOURCES))
      parts.push({ type: "source", sourceType: "url", id: s.url, url: s.url, title: s.title });
    parts.push(...cardParts(steps));
  }
  return parts;
}

export function hasPendingApproval(activity: ActivityState | undefined): boolean {
  return !!activity?.steps.some((s) => s.kind === "approval" && s.status === "pending");
}
