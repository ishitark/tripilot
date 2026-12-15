import { activityReducer, emptyActivity, type ActivityState } from "./activity-reducer";
import type { SSEEvent } from "./types";

export interface ReplayedTurn {
  activity: ActivityState;
  model?: string;
  langfuseUrl?: string;
  traceId?: string;
  artifacts: { kind: string; url: string; name: string }[];
  trips: { trip_id: string; title: string }[];
}

/**
 * Rebuild a saved assistant turn from its recorded SSE events — the same
 * reducer the live stream uses, so a reloaded chat looks exactly like it did.
 */
export function replayTurn(events: SSEEvent[]): ReplayedTurn {
  const out: ReplayedTurn = { activity: emptyActivity(), artifacts: [], trips: [] };
  for (const d of events) {
    if (d.type === "agent_start" && (d.llm_provider || d.llm_model))
      out.model = `${String(d.llm_provider ?? "")}/${String(d.llm_model ?? "")}`;
    if (d.type === "artifact" && d.url)
      out.artifacts.push({ kind: String(d.kind ?? ""), url: String(d.url), name: String(d.name ?? "") });
    if (d.type === "trip_update" && d.trip_id) {
      const t = { trip_id: String(d.trip_id), title: String(d.title ?? "") };
      out.trips = [...out.trips.filter((x) => x.trip_id !== t.trip_id), t];
    }
    if (d.type === "done") {
      if (typeof d.langfuse_url === "string" && d.langfuse_url) out.langfuseUrl = d.langfuse_url;
      if (typeof d.trace_id === "string" && d.trace_id) out.traceId = d.trace_id;
    }
    out.activity = activityReducer(out.activity, d);
  }
  // A turn saved mid-run (tab closed, backend restart) still renders as finished.
  if (events.length && !out.activity.done) out.activity = activityReducer(out.activity, { type: "done", status: "interrupted" });
  return out;
}

/** Quoted follow-ups are sent as "> quote\n\nquestion"; split them back for display. */
export function splitQuote(content: string): { text: string; quote?: string } {
  const m = content.match(/^((?:> ?.*(?:\n|$))+)\n([\s\S]*)$/);
  if (!m) return { text: content };
  return { quote: m[1].split("\n").map((l) => l.replace(/^> ?/, "")).join("\n").trim(), text: m[2] };
}
