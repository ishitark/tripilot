import { describe, expect, it } from "vitest";
import { replayTurn, splitQuote } from "../replay";
import { activityReducer, emptyActivity } from "../activity-reducer";

describe("replayTurn", () => {
  it("rebuilds tools, sources, model and trace from saved events", () => {
    const r = replayTurn([
      { type: "agent_start", llm_provider: "cohere", llm_model: "command-a" },
      { type: "tool_call_start", id: "t1", tool: "weather_forecast", args: { city: "Goa" } },
      { type: "tool_call_end", id: "t1", result: "{}", latency_ms: 900, sources: [{ title: "OM", url: "https://open-meteo.com" }] },
      { type: "artifact", kind: "pdf", url: "/api/exports/x.pdf", name: "x.pdf" },
      { type: "done", status: "complete", trace_id: "tr1", langfuse_url: "https://lf/x" },
    ]);
    expect(r.model).toBe("cohere/command-a");
    expect(r.traceId).toBe("tr1");
    expect(r.langfuseUrl).toBe("https://lf/x");
    expect(r.artifacts).toHaveLength(1);
    expect(r.activity.done).toBe(true);
    expect(r.activity.steps[0]).toMatchObject({ kind: "tool", status: "done", latencyMs: 900 });
  });

  it("a turn saved mid-run renders finished, not spinning forever", () => {
    const r = replayTurn([{ type: "agent_start" }, { type: "tool_call_start", id: "t1", tool: "x", args: {} }]);
    expect(r.activity.done).toBe(true);
    expect(r.activity.steps[0]).toMatchObject({ status: "done" });
  });

  it("resumed run keeps the approval and marks the decision", () => {
    const r = replayTurn([
      { type: "agent_start" },
      { type: "approval_required", interrupt_id: "i1", tool: "book_hotel", args: {}, description: "" },
      { type: "done", status: "awaiting_approval" },
      { type: "approval_decision", decisions: ["reject"] },
      { type: "agent_start", resumed: true },
      { type: "tool_call_start", id: "t2", tool: "save_trip", args: {} },
      { type: "done", status: "complete" },
    ]);
    expect(r.activity.steps.map((s) => s.kind)).toEqual(["approval", "tool"]);
    expect(r.activity.steps[0]).toMatchObject({ status: "rejected" });
  });
});

describe("reducer: resumed agent_start", () => {
  it("keeps prior steps instead of wiping them", () => {
    const s = activityReducer(
      { steps: [{ kind: "tool", id: "t", tool: "x", args: {}, status: "done" }], done: true, status: "awaiting_approval" },
      { type: "agent_start", resumed: true }
    );
    expect(s.steps).toHaveLength(1);
    expect(s.done).toBe(false);
    expect(activityReducer(emptyActivity(), { type: "agent_start" }).steps).toEqual([]);
  });
});

describe("splitQuote", () => {
  it("splits a leading blockquote from the question", () => {
    expect(splitQuote("> Goa is a former colony\n\nWhich beach?")).toEqual({ quote: "Goa is a former colony", text: "Which beach?" });
    expect(splitQuote("plain question")).toEqual({ text: "plain question" });
  });
});
