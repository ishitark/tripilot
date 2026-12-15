import { describe, expect, it } from "vitest";
import { activityReducer, emptyActivity } from "../activity-reducer";
import { activityToParts } from "../parts";

describe("guardrail notices", () => {
  it("a notice sent before agent_start survives the reset and renders above the text", () => {
    let s = activityReducer(emptyActivity(), { type: "guardrail", kind: "pii_masked", message: "Removed card number" });
    s = activityReducer(s, { type: "agent_start", agent: "TripPilot" });
    expect(s.notices).toEqual([{ kind: "pii_masked", message: "Removed card number" }]);
    const parts = activityToParts(s, "Plan ready");
    expect(parts[0]).toMatchObject({ type: "data-notice", data: { message: "Removed card number" } });
    expect(parts[1]).toEqual({ type: "text", text: "Plan ready" });
  });

  it("notice events without a message add nothing visible", () => {
    const s = activityReducer(emptyActivity(), { type: "notice", kind: "budget" });
    expect(activityToParts(s, "")).toEqual([]);
  });
});

describe("ask_user question", () => {
  it("stores the question, hides the ask_user tool row and renders a data-ask part after the text", () => {
    let s = activityReducer(emptyActivity(), { type: "agent_start" });
    s = activityReducer(s, { type: "tool_call_start", id: "c1", tool: "ask_user", args: {} });
    s = activityReducer(s, { type: "ask_user", interrupt_id: "i1", question: "How many people?", options: ["1", "2", ""] });
    s = activityReducer(s, { type: "done", status: "awaiting_input" });
    expect(s.steps).toEqual([]);
    expect(s.question).toEqual({ id: "i1", question: "How many people?", options: ["1", "2"] });
    const parts = activityToParts(s, "Quick question first.");
    expect(parts[0]).toEqual({ type: "text", text: "Quick question first." });
    expect(parts[1]).toMatchObject({ type: "data-ask", data: { question: "How many people?" } });
  });
});

describe("plan mode", () => {
  it("plan_approval shows a plan card; plan_decision records the outcome and edited text", () => {
    let s = activityReducer(emptyActivity(), { type: "agent_start" });
    s = activityReducer(s, { type: "tool_call_start", id: "p", tool: "exit_plan_mode", args: {} });
    s = activityReducer(s, { type: "plan_approval", interrupt_id: "i1", plan: "## Plan" });
    expect(s.steps).toEqual([]);
    expect(activityToParts(s, "")[0]).toMatchObject({ type: "data-plan", data: { plan: "## Plan", status: "pending" } });
    s = activityReducer(s, { type: "plan_decision", decision: "edit", plan: "## Plan v2" });
    expect(s.plan).toEqual({ id: "i1", plan: "## Plan v2", status: "edit" });
    s = activityReducer(s, { type: "agent_start", resumed: true });
    expect(s.plan?.status).toBe("edit");
  });
});
