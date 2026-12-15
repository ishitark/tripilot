import { describe, expect, it } from "vitest";
import { activityToParts, hasPendingApproval, parseResult, PLAN_TOOL, SUBAGENT_TOOL } from "../parts";
import type { ActivityState } from "../activity-reducer";

const act = (steps: ActivityState["steps"], done = false): ActivityState => ({ steps, done, status: "" });

describe("activityToParts", () => {
  it("text only when there is no activity", () => {
    expect(activityToParts(undefined, "hi")).toEqual([{ type: "text", text: "hi" }]);
    expect(activityToParts(undefined, "")).toEqual([]);
  });

  it("running tool has no result; finished tool carries result + step artifact", () => {
    const running = activityToParts(act([{ kind: "tool", id: "t1", tool: "weather_forecast", args: { city: "Goa" }, status: "running" }]), "");
    expect(running[0]).toMatchObject({ type: "tool-call", toolCallId: "t1", toolName: "weather_forecast", args: { city: "Goa" } });
    expect((running[0] as { result?: unknown }).result).toBeUndefined();

    const done = activityToParts(act([{ kind: "tool", id: "t1", tool: "weather_forecast", args: {}, status: "done", result: "sunny" }]), "");
    expect(done[0]).toMatchObject({ result: "sunny", isError: false, artifact: { kind: "tool", id: "t1" } });
  });

  it("error tool is flagged and keeps the error as result", () => {
    const p = activityToParts(act([{ kind: "tool", id: "t1", tool: "x", args: {}, status: "error", error: "boom" }]), "");
    expect(p[0]).toMatchObject({ isError: true, result: "boom" });
  });

  it("plan goes first, thinking → reasoning, sub-agent → task call, text last", () => {
    const p = activityToParts(act([
      { kind: "thinking", id: "th", text: "hmm", status: "done" },
      { kind: "subagent", id: "s1", name: "logistics", task: "route", status: "running", children: [] },
      { kind: "plan", id: "plan", todos: [{ content: "a", status: "pending" }] },
    ]), "answer");
    expect(p.map((x) => x.type)).toEqual(["tool-call", "reasoning", "tool-call", "text"]);
    expect(p[0]).toMatchObject({ toolName: PLAN_TOOL });
    expect(p[2]).toMatchObject({ toolName: SUBAGENT_TOOL, args: { name: "logistics" } });
    expect((p[2] as { result?: unknown }).result).toBeUndefined();
  });

  it("pending approval awaits the user; decided approval has a result", () => {
    const pending = act([{ kind: "approval", id: "a1", interruptId: "i1", tool: "book_hotel", args: {}, description: "", status: "pending" }]);
    expect((activityToParts(pending, "")[0] as { result?: unknown }).result).toBeUndefined();
    expect(hasPendingApproval(pending)).toBe(true);

    const approved = act([{ kind: "approval", id: "a1", interruptId: "i1", tool: "book_hotel", args: {}, description: "", status: "approved" }]);
    expect(activityToParts(approved, "")[0]).toMatchObject({ result: "approved" });
    expect(hasPendingApproval(approved)).toBe(false);
  });

  it("tool timing comes from client timestamps", () => {
    const p = activityToParts(act([{ kind: "tool", id: "t1", tool: "x", args: {}, status: "done", startMs: 1000, endMs: 3500 }]), "");
    expect(p[0]).toMatchObject({ timing: { startedAt: 1000, completedAt: 3500 } });
  });

  it("sources + result cards appear only once the run is done, after the text", () => {
    const weather = JSON.stringify({ city: "Goa", days: [{ date: "2026-10-24", tmax: 30, tmin: 24, rain_pct: 40, code: 3 }] });
    const steps: ActivityState["steps"] = [
      { kind: "tool", id: "w1", tool: "weather_forecast", args: { city: "Goa" }, status: "done", result: weather,
        sources: [{ title: "Open-Meteo", url: "https://open-meteo.com" }] },
      { kind: "tool", id: "w2", tool: "weather_forecast", args: { city: "Goa" }, status: "done", result: weather },
      { kind: "tool", id: "n1", tool: "nearby_places", args: {}, status: "done", result: JSON.stringify({ error: "502" }) },
    ];
    expect(activityToParts(act(steps, false), "ans").map((x) => x.type)).toEqual(["tool-call", "tool-call", "tool-call", "text"]);
    const done = activityToParts(act(steps, true), "ans");
    expect(done.map((x) => x.type)).toEqual(["tool-call", "tool-call", "tool-call", "text", "source", "data-weather_forecast"]);
    expect(done[4]).toMatchObject({ url: "https://open-meteo.com", title: "Open-Meteo" });
    expect(done[5]).toMatchObject({ data: { city: "Goa", _args: { city: "Goa" } } }); // dup call + error result dropped
  });

  it("parseResult handles JSON strings, objects and junk", () => {
    expect(parseResult('{"a":1}')).toEqual({ a: 1 });
    expect(parseResult({ a: 1 })).toEqual({ a: 1 });
    expect(parseResult("Genoa: 18C")).toBeNull();
    expect(parseResult("[1]")).toBeNull();
  });
});
